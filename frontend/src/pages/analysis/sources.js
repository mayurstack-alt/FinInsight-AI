import { createContext } from 'react'
export const AttemptContext = createContext(null)
export function sameAttempt(a, b) {
  return (
    !!a?.report_id &&
    !!a.processing_attempt_id &&
    a.processing_attempt_id === b?.processing_attempt_id &&
    a.report_id === b.report_id
  )
}
function key(input) {
  return JSON.stringify(
    [
      'extracted_financial_id',
      'period',
      'metric_id',
      'scope',
      'source_page',
      'source_table_ref',
      'statement_type',
      'original_unit',
      'normalized_unit',
      'original_value',
      'normalized_value',
      'accounting_basis',
      'currency',
    ].map((k) => input[k]),
  )
}
export function references(point, evidence) {
  const records = new Map(evidence.map((e) => [key(e), e]))
  const matched = new Set()
  let missing = false
  function visit(node) {
    if (node.metric_id && 'source_page' in node) {
      const row = records.get(key(node))
      if (row) matched.add(row)
      else missing = true
    }
    node.inputs?.forEach(visit)
  }
  visit(point)
  return { rows: [...matched], missing }
}
export function pageNumber(value) {
  return Number.isSafeInteger(value) && value > 0 ? value : null
}
