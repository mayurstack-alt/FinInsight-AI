import assert from 'node:assert/strict'
import test from 'node:test'
import {
  sameAttempt,
  references,
  pageNumber,
} from '../src/pages/analysis/sources.js'
import { changes, validAvatar } from '../src/lib/profile.js'

test('evidence requires a matching report and successful attempt', () => {
  const a = { report_id: 'one', processing_attempt_id: 'first' }
  assert.equal(sameAttempt(a, { ...a }), true)
  assert.equal(sameAttempt(a, { ...a, report_id: 'two' }), false)
  assert.equal(sameAttempt(a, { ...a, processing_attempt_id: 'second' }), false)
  assert.equal(sameAttempt({}, {}), false)
})

test('match nested references without substituting other years, pages or values', () => {
  const ref = {
    period: '2026',
    metric_id: 'revenue',
    source_page: 5,
    original_value: '0',
  }
  const point = { inputs: [{ inputs: [ref, ref] }] }
  const others = [
    { ...ref, period: '2025' },
    { ...ref, source_page: 6 },
    { ...ref, original_value: null },
  ]
  assert.deepEqual(references(point, others), { rows: [], missing: true })
  assert.deepEqual(references(point, [...others, ref]), {
    rows: [ref],
    missing: false,
  })
})

test('only positive PDF page numbers become links', () => {
  for (const value of [0, -1, null, '1#fragment', 1.5])
    assert.equal(pageNumber(value), null)
  assert.equal(pageNumber(1), 1)
})

test('avatar URLs reject credentials, invalid hosts and unsafe protocols', () => {
  for (const url of [
    'https://u:p@example.com/a',
    'https:///a',
    'javascript:alert(1)',
    'data:image/png,x',
    'https://a b',
    'https://host/' + 'x'.repeat(2048),
  ])
    assert.equal(validAvatar(url), false)
  assert.equal(validAvatar('https://example.com/image.png'), true)
  assert.equal(validAvatar(''), true)
})

test('patch only changed editable fields, including explicit avatar clearing', () => {
  const user = {
    full_name: 'A',
    avatar_url: 'https://example.com/a',
    email: 'read-only',
  }
  assert.deepEqual(changes(user, ' A ', user.avatar_url), {})
  assert.deepEqual(changes(user, 'B ', ''), { full_name: 'B', avatar_url: '' })
})
