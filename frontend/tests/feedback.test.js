import test from 'node:test'
import assert from 'node:assert/strict'
import { requestMessage } from '../src/lib/requestMessage.js'

test('network, authentication, permission and throttling failures have distinct guidance', () => {
  assert.match(requestMessage(), /Connection/)
  assert.match(requestMessage(401), /sign in/)
  assert.match(requestMessage(403), /access/)
  assert.match(requestMessage(404), /no longer available/)
  assert.match(requestMessage(429), /Wait/)
})

test('validation notices remain readable without a body and server failures suppress details', () => {
  assert.match(requestMessage(422), /fields/)
  for (const status of [500, 502, 503])
    assert.match(requestMessage(status), /temporarily unavailable/)
})
