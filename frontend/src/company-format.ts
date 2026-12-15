export function companyMoney(value: string, currency = 'INR') {
  const [whole, fraction] = value.split('.')
  const grouped = currency === 'INR'
    ? whole.replace(/(\d)(?=(?:\d{2})*\d{3}$)/g, '$1,')
    : whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return `${currency === 'INR' ? '₹' : currency + ' '}${grouped}${fraction ? '.' + fraction : ''}`
}

export function turnoverChange(previous: string, current: string) {
  const scale = Math.max(...[previous, current].map(amount => amount.split('.')[1]?.length ?? 0))
  const integer = (amount: string) => {
    const [whole, fraction = ''] = amount.split('.')
    return BigInt(whole + fraction.padEnd(scale, '0'))
  }
  const delta = integer(current) - integer(previous)
  const sign = delta < 0n ? '-' : ''
  const digits = (delta < 0n ? -delta : delta).toString().padStart(scale + 1, '0')
  return sign + (scale ? digits.slice(0, -scale) + '.' + digits.slice(-scale) : digits)
}
