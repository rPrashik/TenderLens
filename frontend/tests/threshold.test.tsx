import { expect, it } from 'vitest'
import { formatThreshold } from '../src/threshold'

it('formats precise Indian currency without converting through floating point', () => {
  expect(formatThreshold({operator: 'greater_than', numeric_value: '3000000', currency: 'INR'})).toEqual({
    text: '> ₹30 lakh', description: 'Greater than ₹30 lakh',
  })
  expect(formatThreshold({operator: 'equal', numeric_value: '3000000.01', currency: 'INR'}).text).toBe('= ₹30.0000001 lakh')
})

it('names comparison symbols and preserves unknown requirements and boundaries', () => {
  expect(formatThreshold({operator: 'greater_than_or_equal', numeric_value: '100', unit: 'computers'}).description)
    .toBe('Greater than or equal to 100 computers')
  expect(formatThreshold({operator: 'less_than_or_equal', numeric_value: '5'}).text).toBe('≤ 5')
  expect(formatThreshold({operator: 'between', numeric_value: '3', numeric_upper_bound: '5', unit: 'years'}).text)
    .toBe('3–5 years (boundaries unspecified)')
  expect(formatThreshold({operator: 'between', numeric_value: '3', numeric_upper_bound: '5', original_requirement: 'Both endpoints inclusive'}).description)
    .toBe('Between 3 and 5, inclusive')
  expect(formatThreshold({operator: 'required', text_value: 'ISO 27001'}).text).toBe('ISO 27001 required')
  expect(formatThreshold({operator: 'unknown', numeric_value: '3'}).text).toBe('3 (comparison unspecified)')
  expect(formatThreshold({}).text).toBe('Unspecified')
})
