type Threshold = {
  operator?: string | null
  numeric_value?: string | null
  numeric_upper_bound?: string | null
  currency?: string | null
  unit?: string | null
  text_value?: string | null
  original_numeric_value?: string | null
  original_requirement?: string
}

const comparisons: Record<string, [string, string]> = {
  greater_than: ['>', 'Greater than'], greater_than_or_equal: ['≥', 'Greater than or equal to'],
  less_than: ['<', 'Less than'], less_than_or_equal: ['≤', 'Less than or equal to'], equal: ['=', 'Equal to'],
}

function decimal(value: string, indian: boolean) {
  const [whole, fraction] = value.split('.')
  const grouped = indian
    ? whole.replace(/(\d)(?=(?:\d{2})*\d{3}$)/g, '$1,')
    : whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return fraction ? grouped + '.' + fraction : grouped
}

function amount(value: string, currency?: string | null, unit?: string | null) {
  if (!/^-?\d+(?:\.\d+)?$/.test(value)) return [value, unit, currency].filter(Boolean).join(' ')
  if (currency === 'INR') {
    const [whole, fraction = ''] = value.replace(/^-/, '').split('.')
    const significant = whole.replace(/^0+(?=\d)/, '')
    const sign = value.startsWith('-') ? '-' : ''
    const scale = significant.length >= 8 ? 7 : significant.length >= 6 ? 5 : 0
    if (scale) {
      const cut = significant.length - scale
      const remainder = (significant.slice(cut) + fraction).replace(/0+$/, '')
      return `₹${sign}${decimal(significant.slice(0, cut), true)}${remainder ? '.' + remainder : ''} ${scale === 7 ? 'crore' : 'lakh'}`
    }
    return `₹${decimal(value, true)}`
  }
  return [decimal(value, false), unit, currency].filter(Boolean).join(' ')
}

export function formatThreshold(input: Threshold): {text: string; description: string} {
  const operator = input.operator || 'unknown'
  const raw = input.original_numeric_value || input.text_value || ''
  const value = input.numeric_value != null ? amount(input.numeric_value, input.currency, input.unit) : raw
  if (operator === 'between' && input.numeric_value != null && input.numeric_upper_bound != null) {
    const end = amount(input.numeric_upper_bound, input.currency, input.unit)
    const wording = input.original_requirement || ''
    const singleEndpoint = /\b(?:lower|upper|min(?:imum)?|max(?:imum)?|left|right|start|end)\s+(?:bound(?:ary)?|endpoint)\b/i.test(wording)
    const boundary = !singleEndpoint && /\binclusive\b/i.test(wording) && !/\bexclusive\b/i.test(wording)
      ? 'inclusive' : !singleEndpoint && /\bexclusive\b/i.test(wording) && !/\binclusive\b/i.test(wording)
        ? 'exclusive' : 'boundaries unspecified'
    const start = !input.currency && input.unit ? amount(input.numeric_value) : value
    return {text: `${start}–${end} (${boundary})`, description: `Between ${value} and ${end}, ${boundary}`}
  }
  if (value && comparisons[operator]) {
    const [symbol, description] = comparisons[operator]
    return {text: `${symbol} ${value}`, description: `${description} ${value}`}
  }
  if (value && (operator === 'required' || operator === 'prohibited')) {
    const text = `${value} ${operator}`
    return {text, description: text}
  }
  if (value) return {text: `${value} (comparison unspecified)`, description: `${value}, comparison unspecified`}
  const status = operator === 'required' ? 'Required' : operator === 'prohibited' ? 'Prohibited' : 'Unspecified'
  return {text: status, description: status}
}
