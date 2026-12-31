import assert from 'node:assert/strict'
import test from 'node:test'
import { createClient } from './src/management/api.ts'

test('only same-origin calls carry a device and the last verified browser session', async () => {
  const calls: {url:string, headers: Headers}[] = []
  const client = createClient(async () => 'e'.repeat(64), async (url, init) => {
    calls.push({url: String(url), headers: new Headers(init?.headers)})
    return Response.json(calls.length === 1 ? {trusted:true, session_id:'one'} : {items:[]})
  })
  await client('auth.status')
  await client('review.list')
  assert.equal(calls[0].url, '/api/auth.status')
  assert.equal(calls[0].headers.get('x-suibili-device'), 'e'.repeat(64))
  assert.equal(calls[1].headers.get('x-suibili-session'), 'one')
  assert.equal(calls[1].url, '/api/review.list')
})

test('a delayed page from the previous account cannot appear under a new login', async () => {
  let finish!: (r: Response) => void
  let started!: () => void
  const ready = new Promise<void>(resolve => {started = resolve})
  let session = 'one'
  const client = createClient(async () => 'e'.repeat(64), async (url) => {
    if (String(url).endsWith('auth.status')) return Response.json({trusted:true, session_id:session})
    started()
    return new Promise<Response>(resolve => {finish = resolve})
  })
  await client('auth.status')
  const page = client('library.list')
  await ready
  session = 'two'
  await client('auth.status')
  finish(Response.json({items:[{title:'old-title'}]}))
  await assert.rejects(page, /^Error: SESSION_EXPIRED$/)
})

test('only stable error codes reach the interface; unknown writes are never retried', async () => {
  let count = 0
  const client = createClient(async () => 'e'.repeat(64), async () => {
    count++
    return Response.json({error:'PRIVATE MARKER: invalid upstream text'}, {status:500})
  })
  await assert.rejects(client('review.execute'), /^Error: BAD_RESPONSE$/)
  assert.equal(count,1)
})
