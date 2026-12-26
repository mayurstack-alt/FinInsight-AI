const labels = {
  insufficient_historical_periods:
    'Too few consecutive reporting periods are available.',
  financial_inputs_unavailable:
    'Required financial inputs could not be verified.',
  incompatible_reporting_periods: 'The reporting periods are not comparable.',
  incompatible_receivable_days_methods:
    'Receivable days were measured using incompatible methods.',
  missing_prior_period: 'No prior reporting period is available.',
  interest_components_incomplete_or_unclassified:
    'Debt-related interest could not be isolated',
  lease_total_verified_borrowings_incomplete:
    'Lease amounts are verified but borrowings are incomplete',
  decline_pp: 'Margin decline',
  decline_pp_above: 'Margin decline above',
  net_income: 'Net profit',
  ocf_to_net_income: 'Cash conversion',
  reported_operating_profit_margin: 'Reported operating profit margin',
  management_adjusted_operating_profit_margin:
    'Management-adjusted operating margin',
  reported_operating_income: 'Reported operating profit',
  net_cash_from_operations: 'Operating cash flow',
  net_cash_from_investing: 'Investing cash flow',
  net_cash_from_financing: 'Financing cash flow',
  ebitda: 'EBITDA',
  financial_health: 'Financial health score',
  missing_or_undisclosed: 'Missing or undisclosed',
  unresolved_disclosure: 'Disclosure could not be verified',
  unreliable: 'Unreliable inputs',
  missing_input: 'Required figure missing',
  invalid_or_unreliable_input: 'Inputs could not be verified',
  legacy_snapshot_missing_evidence: 'Unavailable in this earlier report',
  unresolved_financial_inputs: 'Required figures could not be verified',
  gross_profit_or_complete_direct_costs_not_disclosed_as_resolved:
    'Gross profit or direct costs could not be verified',
}
export function label(key) {
  if (!key) return 'Unavailable'
  return (
    labels[key] ||
    key.replaceAll('_', ' ').replace(/^./, (c) => c.toUpperCase())
  )
}
export function reason(point) {
  return (
    point?.limitation ||
    label(point?.reason_codes?.[0] || point?.reason || point?.availability)
  )
}
export const fy = (period) =>
  period
    ? /^\d{4}$/.test(period)
      ? 'FY ' + period
      : period
    : 'Period unavailable'
export const money = (p) => ['currency_unit', 'currency'].includes(p.unit)
export function unit(p) {
  if (money(p))
    return p.currency === 'INR' ? 'INR crore' : p.currency || 'Currency units'
  return (
    {
      percent: '%',
      percentage_points: 'pp',
      days: 'days',
      times: '×',
      ratio: '×',
      score: 'points',
    }[p.unit] ||
    p.unit ||
    ''
  )
}
// Keep decimal strings until display. Only the chart coordinates use floating point.
export function scaled(p) {
  return money(p) && p.currency === 'INR' ? p.value + 'e-7' : p.value
}
const standard = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 })
const precise = new Intl.NumberFormat('en-IN', { maximumSignificantDigits: 4 })
export function number(value) {
  if (value == null) return 'Unavailable'
  const formatted = standard.format(value)
  return ['0', '-0'].includes(formatted) && Number(value) !== 0
    ? precise.format(value)
    : formatted
}
export function format(p, signed = false) {
  if (p?.value == null) return 'Unavailable'
  const n = number(scaled(p))
  const prefix = signed && Number(p.value) > 0 ? '+' : ''
  const suffix = unit(p)
  return prefix + n + (['%', '×', ''].includes(suffix) ? '' : ' ') + suffix
}
export function exact(p) {
  return p?.value == null
    ? reason(p)
    : p.value + ' ' + (money(p) ? p.currency || 'currency units' : unit(p))
}
export function scoreState(h) {
  if (h?.availability === 'complete' && h.overall_score != null)
    return { value: h.overall_score, grade: h.grade }
  const b = h?.provisional_bounds
  if (h?.availability === 'provisional' && b?.lower != null && b?.upper != null)
    return { range: number(b.lower) + ' – ' + number(b.upper) }
  return {}
}
