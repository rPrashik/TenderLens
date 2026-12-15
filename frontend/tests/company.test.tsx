import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { CompanyEditor } from '../src/company-editor'
import { formValues, sections } from '../src/company-fields'
import { companyMoney, turnoverChange } from '../src/company-format'

it('keeps financial decimals and preserves zero and missing values in form data', () => {
  const result = formValues(sections.financials.fields, {
    financial_year: '2024-25', period_start: '2024-04-01', period_end: '2025-03-31',
    total_turnover: '1.23456789012345 crore', maintenance_turnover: '0', currency: 'inr',
  })
  expect(result).toMatchObject({total_turnover: '1.23456789012345 crore', maintenance_turnover: '0',
    software_development_turnover: null, currency: 'INR'})
  expect(companyMoney('12345678.012345')).toBe('₹1,23,45,678.012345')
  expect(turnoverChange('99999999999999999.01', '99999999999999999.00')).toBe('-0.01')
})

it('explains missing completion dates before sending a project form', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
  try {
    render(<QueryClientProvider client={new QueryClient()}>
      <CompanyEditor title="Add project" fields={sections.projects.fields} path="/company/records/projects" close={() => undefined} />
    </QueryClientProvider>)
    fireEvent.change(screen.getByLabelText('Project name'), {target: {value: 'Hardware support'}})
    fireEvent.change(screen.getByLabelText('Client organization'), {target: {value: 'Example college'}})
    fireEvent.change(screen.getByLabelText('Client type'), {target: {value: 'Education'}})
    fireEvent.change(screen.getByLabelText('Start date'), {target: {value: '2016-01-01'}})
    fireEvent.change(screen.getByLabelText('Project status'), {target: {value: 'completed'}})
    fireEvent.click(screen.getByRole('button', {name: 'Save'}))
    expect(await screen.findByRole('alert')).toHaveTextContent('Enter a completion date for the completed project.')
    expect(fetch).not.toHaveBeenCalled()
  } finally {
    fetch.mockRestore()
  }
})
