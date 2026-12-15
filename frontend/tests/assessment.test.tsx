import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { expect, it } from 'vitest'
import { AssessmentResults } from '../src/assessment'

it('separates threshold satisfaction, evidence gaps and incomplete source coverage', () => {
  render(<MemoryRouter><AssessmentResults run={{
    id: 4, eligibility_run_id: 2, created_at: '2026-12-14', overall: 'manual_review_required',
    engine_version: '1.0', evidence_gaps: 1, reference_date: null, reference_basis: 'Competing dates',
    source_filename: 'tender.pdf', freshness_reasons: ['Company facts changed.'], outdated: true,
    partial_coverage: true, unresolved_clauses: ['p3c4'], groups: [],
    counts: {met: 1, not_met: 0, requires_review: 0, insufficient_information: 0, not_applicable: 0},
    results: [{criterion_id: 'E-001', criterion_name: 'Maintenance turnover', category: 'financial',
      mandatory_status: 'mandatory', operator: 'greater_than', numeric_value: '3000000', currency: 'INR',
      outcome: 'met', evidence_readiness: 'unverified', document_id: 1, source_pages: [9],
      original_requirement: 'More than INR 30 lakh per year.', normalized_requirement: 'Annual maintenance turnover',
      company_value: '3400000', explanation: 'The recorded value exceeds the threshold.', missing: [], recommended_action: 'Verify the evidence.',
      rule: 'financial.maintenance_turnover', rule_version: '1.0', reference_date: '2016-03-31', reference_basis: 'Explicit cutoff',
      verification_status: 'verified', evidence_quotes: [], facts: [], company_evidence: [], calculation: []}],
  }} /></MemoryRouter>)
  expect(screen.getByText(/Source coverage is incomplete/)).toBeVisible()
  expect(screen.getByText('Potentially outdated')).toBeVisible()
  expect(screen.getByRole('cell', {name: /^Met$/})).toBeVisible()
  expect(screen.getByRole('cell', {name: /^Unverified$/})).toBeVisible()
  fireEvent.click(screen.getByRole('button', {name: 'Explain Maintenance turnover'}))
  expect(screen.getByRole('dialog')).toHaveTextContent('The recorded value exceeds the threshold.')
  expect(screen.getByRole('dialog')).toHaveTextContent('Verify the evidence.')
})
