// Keep the reader's comparison boundaries, including singleton observations.
export function segments(id, series, start = '') {
  const health = id === 'financial_health'
  const result = []
  for (const group of health ? [series] : series) {
    let last
    for (const point of group) {
      if (point.period < start) continue
      const p = health ? { ...point, unit: 'score' } : point
      if (
        !last ||
        p.value == null ||
        last.value == null ||
        Number(p.period) - Number(last.period) !== 1 ||
        ['scope', 'currency', 'methodology_version', 'unit'].some(
          (k) => last[k] !== p[k],
        ) ||
        (health && !p.methodology_version)
      )
        result.push([])
      result.at(-1).push(p)
      last = p
    }
  }
  return result
}
