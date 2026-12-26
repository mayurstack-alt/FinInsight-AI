import test from 'node:test'
import assert from 'node:assert/strict'
import { format, exact, scoreState } from '../src/pages/analysis/format.js'
import { segments } from '../src/pages/analysis/series.js'

test('only a complete score has a grade, including verified zero', () => {
  const score = { overall_score: '0', grade: 'High Risk' }
  assert.deepEqual(scoreState({ ...score, availability: 'complete' }), {
    value: '0',
    grade: score.grade,
  })
  assert.deepEqual(scoreState({ ...score, availability: 'unavailable' }), {})
  assert.deepEqual(
    scoreState({
      ...score,
      availability: 'provisional',
      provisional_bounds: { lower: '0', upper: '5' },
    }),
    { range: '0 – 5' },
  )
})

test('financial formatting preserves absent, zero and sub-cent values', () => {
  const cash = { unit: 'currency_unit', currency: 'INR' }
  assert.equal(format({ ...cash, value: null }), 'Unavailable')
  assert.equal(format({ ...cash, value: '0.000000' }), '0 INR crore')
  assert.equal(format({ ...cash, value: '1' }), '0.0000001 INR crore')
  assert.equal(
    format({ unit: 'percentage_points', value: '1.008' }, true),
    '+1.01 pp',
  )
  assert.equal(
    exact({ ...cash, value: '123456789123456789.123' }),
    '123456789123456789.123 INR',
  )
})

test('trend filtering respects backend boundaries, year gaps and nulls', () => {
  const points = ['2019', '2020', '2021', '2023', '2024', '2025'].map(
    (period) => ({ period, value: '0' }),
  )
  points[4].value = null
  const data = [points.slice(0, 2), points.slice(2)]
  assert.deepEqual(
    segments('revenue', data).map((g) => g.length),
    [2, 1, 1, 1, 1],
  )
  assert.deepEqual(segments('revenue', data, '2023').flat(), points.slice(3))
})

test('health comparisons require the same methodology, currency and scope', () => {
  const score = {
    period: '2024',
    value: '80',
    methodology_version: 'it_services_v2',
    currency: 'INR',
    scope: 'consolidated',
  }
  const compare = (changes) =>
    segments('financial_health', [
      score,
      { ...score, period: '2025', ...changes },
    ]).length
  assert.equal(compare({}), 1)
  assert.equal(compare({ methodology_version: 'it_services_v1' }), 2)
  assert.equal(compare({ scope: 'standalone' }), 2)
  assert.equal(compare({ currency: 'USD' }), 2)
})
