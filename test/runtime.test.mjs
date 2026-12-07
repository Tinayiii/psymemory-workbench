import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdtemp, rmdir } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { PassThrough } from 'node:stream'
import test from 'node:test'
import { MissingRuntimeComponentError, SidecarRuntime, parseReadyLine, rewriteLaunchHostname, validateFrameRequest } from '../dsh/runtime.js'

test('missing runtime dependency allows the workbench to load and retry checks', async () => {
  const root = await mkdtemp(join(tmpdir(), 'psy-memory-missing-component-'))
  const runtime = new SidecarRuntime({
    root,
    projectRoot: '',
    runtimeDir: '',
    startupTimeoutMs: 1000,
    spawnProcess: () => assert.fail('Do not start a system Python when the prerequisite is missing'),
  })
  try {
    for (const origin of ['http://127.0.0.1:4567', 'http://127.0.0.1:4568']) {
      await assert.rejects(runtime.ensure(origin), MissingRuntimeComponentError)
    }
  } finally {
    await runtime.dispose()
    await rmdir(root)
  }
})

function fakeChild() {
  const child = new EventEmitter()
  child.stdout = new PassThrough()
  child.stderr = new PassThrough()
  child.exitCode = null
  child.signalCode = null
  child.pid = 4242
  child.kill = () => true
  return child
}

test('accepts only the pinned DSH bridge URL with an exact loopback Host and Origin', () => {
  const bridgeUrl = 'http://dsh.internal/api/psy-memory-dsh/runtime'
  const request = new Request(bridgeUrl, {
    method: 'POST',
    headers: { host: '127.0.0.1:4567', origin: 'http://127.0.0.1:4567' },
  })
  assert.equal(validateFrameRequest(request), 'http://127.0.0.1:4567')
  assert.throws(() => validateFrameRequest(new Request(bridgeUrl, {
    method: 'POST',
    headers: { host: '127.0.0.1:4567', origin: 'http://127.0.0.1:9999' },
  })), /Host/)
  assert.throws(() => validateFrameRequest(new Request(bridgeUrl, {
    method: 'POST',
    headers: { host: 'example.com:4567', origin: 'http://example.com:4567' },
  })), /loopback HTTP Host/)
  assert.throws(() => validateFrameRequest(new Request('http://127.0.0.1:4567/api/psy-memory-dsh/runtime', {
    method: 'POST',
    headers: { host: '127.0.0.1:4567', origin: 'http://127.0.0.1:4567' },
  })), /DSH bridge route/)
  assert.throws(() => validateFrameRequest(new Request(`${bridgeUrl}?unexpected=1`, {
    method: 'POST',
    headers: { host: '127.0.0.1:4567', origin: 'http://127.0.0.1:4567' },
  })), /DSH bridge route/)
})

test('accepts only the fixed native shell marker with a loopback Host', () => {
  const bridgeUrl = 'http://dsh.internal/api/psy-memory-dsh/runtime'
  const nativeHeaders = { host: '127.0.0.1:4567', 'x-psy-memory-frame-origin': 'dsh-desktop://harness' }
  assert.equal(validateFrameRequest(new Request(bridgeUrl, {
    method: 'POST', headers: nativeHeaders,
  })), 'dsh-desktop://harness')
  assert.equal(validateFrameRequest(new Request(bridgeUrl, {
    method: 'POST', headers: { ...nativeHeaders, origin: 'http://127.0.0.1:4567' },
  })), 'dsh-desktop://harness')
  assert.throws(() => validateFrameRequest(new Request(bridgeUrl, {
    method: 'POST', headers: { ...nativeHeaders, 'x-psy-memory-frame-origin': 'dsh-desktop://other' },
  })), /invalid native frame marker/)
  assert.throws(() => validateFrameRequest(new Request(bridgeUrl, {
    method: 'POST', headers: { ...nativeHeaders, host: 'example.com:4567' },
  })), /loopback HTTP Host/)
  assert.throws(() => validateFrameRequest(new Request(bridgeUrl, {
    method: 'POST', headers: { ...nativeHeaders, origin: 'null' },
  })), /valid Origin/)
})

test('parses the authenticated ready URL and rejects unsafe output', () => {
  const ready = parseReadyLine('PSYMEMORY_DSH_READY {"origin":"http://127.0.0.1:8765","url":"http://127.0.0.1:8765/dsh/start?token=opaque","ingest_token":"12345678901234567890123456789012"}')
  assert.equal(ready.origin, 'http://127.0.0.1:8765')
  assert.equal(new URL(ready.url).searchParams.get('token'), 'opaque')
  assert.equal(ready.ingestToken, '12345678901234567890123456789012')
  assert.throws(() => parseReadyLine('PSYMEMORY_DSH_READY {"origin":"http://0.0.0.0:8765","url":"http://0.0.0.0:8765/dsh/start?token=opaque","ingest_token":"12345678901234567890123456789012"}'), /unsafe/)
  assert.throws(() => parseReadyLine('PSYMEMORY_DSH_READY {"origin":"http://127.0.0.1:8765","url":"http://127.0.0.1:8765/dsh/start","ingest_token":"12345678901234567890123456789012"}'), /unsafe/)
  assert.throws(() => parseReadyLine('PSYMEMORY_DSH_READY {"origin":"http://127.0.0.1:8765","url":"http://127.0.0.1:8765/dsh/start?token=opaque"}'), /ingest token/)
})

test('rewrites launch hostname to preserve SameSite cookies', () => {
  const rewritten = rewriteLaunchHostname('http://127.0.0.1:8765/dsh/start?token=opaque', 'http://localhost:4567')
  const url = new URL(rewritten)
  assert.equal(url.hostname, 'localhost')
  assert.equal(url.port, '8765')
  assert.equal(url.searchParams.get('token'), 'opaque')
  const native = new URL(rewriteLaunchHostname('http://127.0.0.1:8765/dsh/start?token=opaque', 'dsh-desktop://harness'))
  assert.equal(native.hostname, '127.0.0.1')
})

test('coalesces startup and disposes the owned child', async () => {
  const child = fakeChild()
  let kills = 0
  const runtime = new SidecarRuntime({
    runtimeDir: process.cwd(),
    projectRoot: process.cwd(),
    pythonCommand: 'python',
    startupTimeoutMs: 1000,
    spawnProcess() {
      queueMicrotask(() => child.stdout.write('PSYMEMORY_DSH_READY {"origin":"http://127.0.0.1:8765","url":"http://127.0.0.1:8765/dsh/start?token=opaque","ingest_token":"12345678901234567890123456789012"}\n'))
      return child
    },
    fetchImpl: async () => Response.json({ status: 'ok' }),
    killTree: async owned => { assert.equal(owned, child); kills += 1 },
  })
  const first = runtime.ensure('http://localhost:4567')
  const second = runtime.ensure('http://localhost:4567')
  assert.equal(first, second)
  const ready = await first
  assert.equal(ready.status, 'ready')
  assert.equal(new URL(ready.url).hostname, 'localhost')
  assert.deepEqual(await runtime.getOrganizeConfig(), { status: 'ok' })
  await assert.rejects(runtime.ensure('http://127.0.0.1:4567'), error => error.status === 409)
  await runtime.dispose()
  assert.equal(kills, 1)
})

test('keeps the ingest token host-only and authenticates write adapter requests', async () => {
  const child = fakeChild()
  const requests = []
  const runtime = new SidecarRuntime({
    runtimeDir: process.cwd(),
    projectRoot: process.cwd(),
    pythonCommand: 'python',
    startupTimeoutMs: 1000,
    spawnProcess() {
      queueMicrotask(() => child.stdout.write('PSYMEMORY_DSH_READY {"origin":"http://127.0.0.1:8765","url":"http://127.0.0.1:8765/dsh/start?token=opaque","ingest_token":"12345678901234567890123456789012"}\n'))
      return child
    },
    fetchImpl: async (input, init = {}) => {
      const url = new URL(input)
      requests.push({ url, init })
      if (url.pathname === '/healthz') return Response.json({ status: 'ok' })
      if (url.pathname === '/__dsh/organize-config') {
        return Response.json({ enabled: false, generation: 0, enabled_at_ms: 0 })
      }
      if (url.pathname === '/__dsh/write-tasks/task-one') {
        return Response.json({ store_id: url.searchParams.get('store_id'), task: { id: 'task-one', status: 'source_saved' } })
      }
      if (url.pathname === '/__dsh/write-tasks/task-one/retry') {
        return Response.json({ store_id: 'store-one', task: { id: 'task-one', status: 'extracting' } })
      }
      if (url.pathname === '/__dsh/review-candidates/candidate-one') {
        return Response.json({
          store_id: url.searchParams.get('store_id') ?? 'store-one',
          candidate_id: 'candidate-one', expected_updated_at: 'v1', proposal: 'candidate',
        })
      }
      return Response.json({ error: 'unexpected' }, { status: 404 })
    },
    killTree: async () => undefined,
  })
  const ready = await runtime.ensureHost()
  assert.equal(ready.frameOrigin, 'dsh-desktop://harness')
  assert.equal('ingestToken' in ready, false)
  assert.deepEqual(await runtime.getOrganizeConfig(), {
    enabled: false, generation: 0, enabled_at_ms: 0,
  })
  assert.equal((await runtime.getOrganizeConfig('session-one')).generation, 0)
  assert.equal(requests.at(-1).url.searchParams.get('conversation_id'), 'session-one')
  assert.equal(requests[1].init.headers.authorization, 'Bearer 12345678901234567890123456789012')
  assert.equal((await runtime.getWriteTask('task-one', 'store-one')).store_id, 'store-one')
  assert.equal((await runtime.retryWriteTask('task-one', 'store-one', {
    user_event_seq: 7, idempotency_key: 'retry-one',
  })).task.status, 'extracting')
  assert.deepEqual(JSON.parse(requests.at(-1).init.body), {
    user_event_seq: 7, idempotency_key: 'retry-one', store_id: 'store-one',
  })
  assert.equal((await runtime.getReviewCandidate('candidate-one', 'store-one')).candidate_id, 'candidate-one')
  await runtime.reviewCandidate('candidate-one', {
    store_id: 'store-one', action: 'confirm', expected_updated_at: 'v1', idempotency_key: 'review-one',
  })
  assert.equal(requests.at(-1).init.method, 'POST')
  assert.equal(requests.at(-1).init.headers.authorization, 'Bearer 12345678901234567890123456789012')
  await runtime.dispose()
})

test('allows a retry after startup failure', async () => {
  const failed = fakeChild()
  const readyChild = fakeChild()
  let attempts = 0
  const runtime = new SidecarRuntime({
    runtimeDir: process.cwd(),
    projectRoot: process.cwd(),
    pythonCommand: 'python',
    startupTimeoutMs: 1000,
    spawnProcess() {
      attempts += 1
      const child = attempts === 1 ? failed : readyChild
      queueMicrotask(() => {
        if (attempts === 1) child.emit('error', new Error('not found'))
        else child.stdout.write('PSYMEMORY_DSH_READY {"origin":"http://127.0.0.1:8766","url":"http://127.0.0.1:8766/dsh/start?token=opaque","ingest_token":"12345678901234567890123456789012"}\n')
      })
      return child
    },
    fetchImpl: async () => Response.json({ status: 'ok' }),
    killTree: async () => undefined,
  })
  await assert.rejects(runtime.ensure('http://127.0.0.1:4567'), /Could not start/)
  const result = await runtime.ensure('http://127.0.0.1:4567')
  assert.equal(result.status, 'ready')
  assert.equal(attempts, 2)
  await runtime.dispose()
})

test('surfaces the Memory Port error reason from the sidecar', async () => {
  const child = fakeChild()
  const runtime = new SidecarRuntime({
    runtimeDir: process.cwd(),
    projectRoot: process.cwd(),
    pythonCommand: 'python',
    startupTimeoutMs: 1000,
    spawnProcess() {
      queueMicrotask(() => child.stdout.write('PSYMEMORY_DSH_READY {"origin":"http://127.0.0.1:8765","url":"http://127.0.0.1:8765/dsh/start?token=opaque","ingest_token":"12345678901234567890123456789012"}\n'))
      return child
    },
    fetchImpl: async input => new URL(input).pathname === '/healthz'
      ? Response.json({ status: 'ok' })
      : Response.json({ error_code: 'migration_required', message: '记忆库升级或版本校验未完成。' }, { status: 503 }),
    killTree: async () => undefined,
  })
  await assert.rejects(runtime.recallMemory({ store_id: 'store-one', query: '小熊' }), error =>
    error.status === 503 && error.message.includes('migration_required') && error.message.includes('记忆库升级'))
  await runtime.dispose()
})
