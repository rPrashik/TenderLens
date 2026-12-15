import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { ImpactEffects } from '../src/amendment-impact'

it('shows both values and warns about losing a mandatory qualification', () => {
  render(<ImpactEffects effects={[{
    domain: 'eligibility', requirement_id: 'E-001', name: 'Annual turnover', mandatory: true,
    impact: 'previously_met_now_not_met', previous_outcome: 'met', revised_outcome: 'not_met',
    previous_wording: 'Greater than INR 30 lakh', revised_wording: 'Greater than INR 50 lakh',
    company_value: 'INR 45 lakh', company_evidence: [], reference_date: '2025-03-31',
    action: 'Review the revised threshold.',
  }]} />)
  expect(screen.getByText('Greater than INR 30 lakh')).toBeVisible()
  expect(screen.getByText('Greater than INR 50 lakh')).toBeVisible()
  expect(screen.getByText(/Recorded company value.*45 lakh/)).toBeVisible()
  expect(screen.getByRole('status')).toHaveTextContent('The company would lose a mandatory qualification.')
})
