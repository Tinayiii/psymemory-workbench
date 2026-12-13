import { spawn } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import { mkdir } from 'node:fs/promises'
import { createInterface } from 'node:readline'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const READY_PREFIX = 'PSYMEMORY_DSH_READY '
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost'])
const DSH_BRIDGE_ORIGIN = 'http://dsh.internal'
const RUNTIME_ROUTE = '/api/psy-memory-dsh/runtime'
const NATIVE_FRAME_ORIGIN = 'dsh-desktop://harness'
const FRAME_ORIGIN_HEADER = 'x-psy-memory-frame-origin'
const SAFE_CONTENT_PATH = '/demo/network-reference-replica.html?dataset=live&view=discovery'
const { version } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
const WINDOWS_COMPONENT = `psy-memory-runtime-${version}-win-x64`

export function resolveSidecarConfig(config) {
  if (config.projectRoot?.trim() || process.platform !== 'win32' || process.arch !== 'x64') {
    return config
  }
  const bundled = fileURLToPath(new URL('../runtime/', import.meta.url))
  const packagedApp = fileURLToPath(new URL('../app/', import.meta.url))
  const installed = config.root && join(config.root, 'components', WINDOWS_COMPONENT)
  const hasPackagedApp = existsSync(join(packagedApp, 'scripts', 'serve_dsh_demo.py'))
  for (const component of [bundled, installed].filter(Boolean)) {
    const projectRoot = hasPackagedApp ? packagedApp : join(component, 'app')
    const pythonCommand = join(component, 'python', 'python.exe')
    if (existsSync(pythonCommand) && existsSync(join(projectRoot, 'scripts', 'serve_dsh_demo.py'))) {
      return {
        ...config,
        projectRoot,
        pythonCommand,
        runtimeDir: config.runtimeDir?.trim() ? config.runtimeDir : join(config.root, 'data'),
      }
    }
  }
  return config
}

export class RuntimeError extends Error {
  constructor(message, status = 503, cause) {
    super(message, cause === undefined ? undefined : { cause })
    this.name = 'RuntimeError'
    this.status = status
  }
}

export class MissingRuntimeComponentError extends RuntimeError {
  constructor(message = `Required PsyMemory runtime component is unavailable: ${WINDOWS_COMPONENT}`) {
    super(message)
  }
}

export function validateFrameRequest(request) {
  const requestUrl = new URL(request.url)
  if (
    request.method !== 'POST' || requestUrl.origin !== DSH_BRIDGE_ORIGIN ||
    requestUrl.pathname !== RUNTIME_ROUTE || requestUrl.search || requestUrl.hash
  ) {
    throw new RuntimeError('Workbench runtime request does not match the DSH bridge route.', 403)
  }

  const host = request.headers.get('host')
  let hostUrl
  try {
    hostUrl = new URL(`http://${host ?? ''}`)
  } catch {
    throw new RuntimeError('Workbench runtime requests require a valid Host.', 403)
  }
  if (
    !LOOPBACK_HOSTS.has(hostUrl.hostname) || !hostUrl.port || hostUrl.username || hostUrl.password ||
    hostUrl.pathname !== '/' || hostUrl.search || hostUrl.hash
  ) {
    throw new RuntimeError('Workbench runtime requests require an explicit loopback HTTP Host.', 403)
  }

  const marker = request.headers.get(FRAME_ORIGIN_HEADER)
  if (marker !== null && marker !== NATIVE_FRAME_ORIGIN) {
    throw new RuntimeError('Workbench runtime request has an invalid native frame marker.', 403)
  }
  const originValue = request.headers.get('origin')
  if (originValue === 'null') {
    throw new RuntimeError('Workbench runtime requests require a valid Origin.', 403)
  }
  if (originValue !== null) {
    let origin
    try {
      origin = new URL(originValue)
    } catch {
      throw new RuntimeError('Workbench runtime requests require a valid Origin.', 403)
    }
    if (
      origin.protocol !== 'http:' || !LOOPBACK_HOSTS.has(origin.hostname) || !origin.port ||
      origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash
    ) {
      throw new RuntimeError('Workbench runtime requests require an explicit loopback HTTP Origin.', 403)
    }
    if (host.toLowerCase() !== origin.host.toLowerCase()) {
      throw new RuntimeError('Host does not match the workbench Origin.', 403)
    }
    if (marker === NATIVE_FRAME_ORIGIN) return NATIVE_FRAME_ORIGIN
    return origin.origin
  }
  if (marker !== NATIVE_FRAME_ORIGIN) {
    throw new RuntimeError('Workbench runtime requests require a valid Origin.', 403)
  }
  if (host.toLowerCase() !== hostUrl.host.toLowerCase()) {
    throw new RuntimeError('Host does not match the workbench Origin.', 403)
  }
  return NATIVE_FRAME_ORIGIN
}

export function parseReadyLine(line) {
  if (!line.startsWith(READY_PREFIX)) return null
  let payload
  try {
    payload = JSON.parse(line.slice(READY_PREFIX.length))
  } catch (error) {
    throw new RuntimeError('PsyMemory sidecar emitted invalid readiness JSON.', 503, error)
  }
  if (
    !payload || typeof payload.origin !== 'string' || typeof payload.url !== 'string' ||
    typeof payload.ingest_token !== 'string' || payload.ingest_token.length < 32
  ) {
    throw new RuntimeError('PsyMemory sidecar readiness is missing origin, url, or ingest token.')
  }
  const origin = new URL(payload.origin)
  const launch = new URL(payload.url)
  if (
    origin.protocol !== 'http:' || origin.hostname !== '127.0.0.1' || !origin.port ||
    origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash ||
    launch.origin !== origin.origin || launch.pathname !== '/dsh/start' ||
    launch.username || launch.password || launch.hash || !launch.searchParams.get('token')
  ) {
    throw new RuntimeError('PsyMemory sidecar readiness contains an unsafe launch URL.')
  }
  return { origin: origin.origin, url: launch.toString(), ingestToken: payload.ingest_token }
}

export function rewriteLaunchHostname(launchUrl, frameOrigin) {
  const launch = new URL(launchUrl)
  if (frameOrigin === NATIVE_FRAME_ORIGIN) return launch.toString()
  const frame = new URL(frameOrigin)
  if (frame.protocol !== 'http:' || !LOOPBACK_HOSTS.has(frame.hostname) || !frame.port) {
    throw new RuntimeError('Frame origin is not an explicit loopback HTTP origin.', 403)
  }
  launch.hostname = frame.hostname
  return launch.toString()
}

function redact(value) {
  return String(value).replace(/([?&]token=)[^&\s]+/gi, '$1[redacted]').slice(-2048)
}

function waitForExit(child, timeoutMs) {
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve(true)
  return new Promise(resolveExit => {
    let settled = false
    const finish = value => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolveExit(value)
    }
    const timer = setTimeout(() => finish(false), timeoutMs)
    child.once('exit', () => finish(true))
  })
}

async function defaultKillTree(child) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return
  child.kill('SIGTERM')
  if (await waitForExit(child, 1500)) return
  if (process.platform !== 'win32' || !Number.isInteger(child.pid) || child.pid <= 0) {
    child.kill('SIGKILL')
    return
  }
  await new Promise(resolveKill => {
    const killer = spawn('taskkill', ['/pid', String(child.pid), '/T', '/F'], {
      windowsHide: true,
      stdio: 'ignore',
    })
    killer.once('error', () => resolveKill())
    killer.once('exit', () => resolveKill())
  })
}

export class SidecarRuntime {
  constructor(options) {
    this.config = options
    this.startupTimeoutMs = options.startupTimeoutMs
    this.spawnProcess = options.spawnProcess ?? spawn
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch
    this.killTree = options.killTree ?? defaultKillTree
    this.logger = options.logger
    this.child = null
    this.startPromise = null
    this.frameOrigin = null
    this.hostAccess = null
    this.disposed = false
  }

  ensureHost() {
    return this.ensure(this.frameOrigin ?? NATIVE_FRAME_ORIGIN)
  }

  ensure(frameOrigin) {
    if (this.disposed) return Promise.reject(new RuntimeError('PsyMemory sidecar has been disposed.'))
    if (this.frameOrigin && this.frameOrigin !== frameOrigin) {
      return Promise.reject(new RuntimeError('PsyMemory sidecar is already bound to another DSH origin.', 409))
    }
    if (this.startPromise) return this.startPromise
    this.frameOrigin = frameOrigin
    const attempt = this.#start(frameOrigin)
    const tracked = attempt.catch(async error => {
      if (this.startPromise === tracked) this.startPromise = null
      this.frameOrigin = null
      this.hostAccess = null
      const child = this.child
      this.child = null
      await this.killTree(child).catch(() => undefined)
      throw error
    })
    this.startPromise = tracked
    return tracked
  }

  async #start(frameOrigin) {
    const config = resolveSidecarConfig(this.config)
    if (!config.projectRoot?.trim()) throw new MissingRuntimeComponentError()
    if (!config.runtimeDir?.trim() || !config.pythonCommand?.trim()) {
      throw new MissingRuntimeComponentError('PsyMemory runtime directory or Python command is missing.')
    }
    const runtimeDir = resolve(config.runtimeDir)
    const projectRoot = resolve(config.projectRoot)
    await mkdir(runtimeDir, { recursive: true })
    const script = join(projectRoot, 'scripts', 'serve_dsh_demo.py')
    const child = this.spawnProcess(config.pythonCommand, [
      script,
      '--runtime-dir', runtimeDir,
      '--port', '0',
      '--frame-origin', frameOrigin,
    ], {
      cwd: projectRoot,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    this.child = child
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')

    let stderr = ''
    child.stderr.on('data', chunk => {
      stderr = redact(`${stderr}${chunk}`)
    })

    const ready = await new Promise((resolveReady, rejectReady) => {
      let settled = false
      const lines = createInterface({ input: child.stdout })
      const finish = (callback, value) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        lines.close()
        callback(value)
      }
      const timer = setTimeout(() => {
        finish(rejectReady, new RuntimeError('Timed out waiting for PsyMemory sidecar readiness.'))
      }, this.startupTimeoutMs)
      lines.on('line', line => {
        try {
          const parsed = parseReadyLine(line)
          if (parsed) finish(resolveReady, parsed)
        } catch (error) {
          finish(rejectReady, error)
        }
      })
      child.once('error', error => {
        finish(rejectReady, new RuntimeError('Could not start the PsyMemory sidecar.', 503, error))
      })
      child.once('exit', code => {
        const detail = stderr ? ` ${stderr}` : ''
        finish(rejectReady, new RuntimeError(`PsyMemory sidecar exited before readiness (code ${code}).${detail}`))
      })
    })

    const healthUrl = new URL('/healthz', ready.origin)
    let response
    try {
      response = await this.fetchImpl(healthUrl, { signal: AbortSignal.timeout(3000) })
    } catch (error) {
      throw new RuntimeError('PsyMemory sidecar health check failed.', 503, error)
    }
    if (!response.ok) throw new RuntimeError(`PsyMemory sidecar health check returned HTTP ${response.status}.`)
    const health = await response.json().catch(() => null)
    if (!health || health.status !== 'ok') throw new RuntimeError('PsyMemory sidecar health response is invalid.')

    this.hostAccess = { origin: ready.origin, ingestToken: ready.ingestToken }

    child.once('exit', code => {
      if (this.child !== child || this.disposed) return
      this.logger?.warn?.('PsyMemory sidecar stopped (code %s).', code)
      this.child = null
      this.startPromise = null
      this.frameOrigin = null
      this.hostAccess = null
    })
    if (child.exitCode !== null || child.signalCode !== null) {
      throw new RuntimeError('PsyMemory sidecar exited during its health check.')
    }
    const url = rewriteLaunchHostname(ready.url, frameOrigin)
    const contentUrl = new URL(SAFE_CONTENT_PATH, url).toString()
    return { status: 'ready', url, contentUrl, frameOrigin }
  }

  async getOrganizeConfig(conversationId) {
    if (conversationId === undefined) return this.#hostJson('/__dsh/organize-config')
    this.#validateOpaqueId('conversation', conversationId)
    const query = new URLSearchParams({ conversation_id: conversationId })
    return this.#hostJson(`/__dsh/organize-config?${query}`)
  }

  async getPersonNamePolicy() {
    return this.#hostJson('/__dsh/person-name-policy')
  }

  async submitConversationCapture(payload) {
    return this.#hostJson('/__dsh/conversation-captures', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(180000),
    })
  }

  async getWriteTask(taskId, storeId) {
    if (typeof taskId !== 'string' || !/^[A-Za-z0-9._:-]{1,160}$/.test(taskId)) {
      throw new RuntimeError('PsyMemory write task id is invalid.', 400)
    }
    if (typeof storeId !== 'string' || !/^[A-Za-z0-9._:-]{1,160}$/.test(storeId)) {
      throw new RuntimeError('PsyMemory write task store id is invalid.', 400)
    }
    const query = new URLSearchParams({ store_id: storeId })
    return this.#hostJson(`/__dsh/write-tasks/${encodeURIComponent(taskId)}?${query}`)
  }

  async listPendingReviews(storeId, {limit = 30, cursor, scope = 'pending', connection_id} = {}) {
    this.#validateOpaqueId('store', storeId)
    const query = new URLSearchParams({store_id: storeId, limit: String(limit), scope})
    if (cursor) query.set('cursor', cursor)
    if (connection_id) query.set('connection_id', connection_id)
    return this.#hostJson(`/__dsh/pending-reviews?${query}`)
  }

  async batchReview(storeId, payload) {
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson('/__dsh/batch-reviews', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({...payload, store_id: storeId}),
      signal: AbortSignal.timeout(30000),
    })
  }

  async reviewItem(storeId, payload) {
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson('/__dsh/item-review', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({...payload, store_id: storeId}),
      signal: AbortSignal.timeout(30000),
    })
  }

  async createManualMemory(storeId, payload) {
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson('/__dsh/manual-memory', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({...payload, store_id: storeId}),
      signal: AbortSignal.timeout(30000),
    })
  }

  async editPersonCard(storeId, payload) {
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson('/__dsh/person-card', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({...payload, store_id: storeId}),
      signal: AbortSignal.timeout(30000),
    })
  }

  async listPeopleCards(storeId, {limit = 30, offset = 0, connection_id} = {}) {
    this.#validateOpaqueId('store', storeId)
    const query = new URLSearchParams({store_id: storeId, limit: String(limit), offset: String(offset)})
    if (connection_id) query.set('connection_id', connection_id)
    return this.#hostJson(`/__dsh/people-cards?${query}`)
  }

  async reviewPersonIdentity(storeId, payload) {
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson('/__dsh/person-identity-review', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({...payload, store_id: storeId}),
      signal: AbortSignal.timeout(30000),
    })
  }

  async retryWriteTask(taskId, storeId, payload) {
    if (typeof taskId !== 'string' || !/^[A-Za-z0-9._:-]{1,160}$/.test(taskId)) {
      throw new RuntimeError('PsyMemory write task id is invalid.', 400)
    }
    if (typeof storeId !== 'string' || !/^[A-Za-z0-9._:-]{1,160}$/.test(storeId)) {
      throw new RuntimeError('PsyMemory write task store id is invalid.', 400)
    }
    return this.#hostJson(`/__dsh/write-tasks/${encodeURIComponent(taskId)}/retry`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ ...payload, store_id: storeId }),
      signal: AbortSignal.timeout(180000),
    })
  }

  async retractWriteTask(taskId, storeId, payload) {
    this.#validateOpaqueId('task', taskId)
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson(`/__dsh/write-tasks/${encodeURIComponent(taskId)}/retract`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ ...payload, store_id: storeId }),
    })
  }

  async getReviewCandidate(candidateId, storeId) {
    this.#validateOpaqueId('candidate', candidateId)
    this.#validateOpaqueId('store', storeId)
    const query = new URLSearchParams({ store_id: storeId })
    return this.#hostJson(`/__dsh/review-candidates/${encodeURIComponent(candidateId)}?${query}`)
  }

  async getTaskSource(taskId, storeId) {
    this.#validateOpaqueId('task', taskId)
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson(`/__dsh/write-tasks/${encodeURIComponent(taskId)}/source?${new URLSearchParams({store_id: storeId})}`)
  }

  async sourceAction(sourceId, storeId, action, payload = {}) {
    this.#validateOpaqueId('source', sourceId)
    this.#validateOpaqueId('store', storeId)
    const path = `/__dsh/source-actions/${encodeURIComponent(sourceId)}`
    if (action === 'read') return this.#hostJson(`${path}?${new URLSearchParams({store_id: storeId, source_revision: payload.source_revision ?? ''})}`)
    if (!['correct', 'retract'].includes(action)) throw new RuntimeError('Invalid source action.', 400)
    return this.#hostJson(`${path}/${action}`, {method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({...payload, store_id: storeId}), signal: AbortSignal.timeout(180000)})
  }

  async recallMemory(payload) {
    return this.#hostJson('/__dsh/recall', {method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify(payload)})
  }

  async adjustReadAuthorization(payload) {
    return this.#hostJson('/__dsh/authorization', {method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify(payload), signal: AbortSignal.timeout(30000)})
  }

  async correctTaskSource(taskId, storeId, payload) {
    this.#validateOpaqueId('task', taskId)
    this.#validateOpaqueId('store', storeId)
    return this.#hostJson(`/__dsh/write-tasks/${encodeURIComponent(taskId)}/correct`, {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({...payload, store_id: storeId}), signal: AbortSignal.timeout(180000),
    })
  }

  async reviewCandidate(candidateId, payload) {
    this.#validateOpaqueId('candidate', candidateId)
    return this.#hostJson(`/__dsh/review-candidates/${encodeURIComponent(candidateId)}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(30000),
    })
  }

  #validateOpaqueId(label, value) {
    if (typeof value !== 'string' || !value || value.length > 240 || /[\u0000-\u001f\u007f]/u.test(value)) {
      throw new RuntimeError(`PsyMemory ${label} id is invalid.`, 400)
    }
  }

  async #hostJson(path, init = {}) {
    await this.ensureHost()
    const access = this.hostAccess
    if (!access) throw new RuntimeError('PsyMemory sidecar host access is unavailable.')
    let response
    try {
      response = await this.fetchImpl(new URL(path, access.origin), {
        ...init,
        headers: {
          ...init.headers,
          authorization: `Bearer ${access.ingestToken}`,
        },
        signal: init.signal ?? AbortSignal.timeout(10000),
      })
    } catch (error) {
      throw new RuntimeError('PsyMemory sidecar host request failed.', 503, error)
    }
    const value = await response.json().catch(() => null)
    if (!response.ok || !value || typeof value !== 'object' || Array.isArray(value)) {
      const code = typeof value?.error_code === 'string' && /^[a-z][a-z0-9_]{0,63}$/u.test(value.error_code)
        ? value.error_code : null
      const message = code && typeof value.message === 'string' && value.message.length <= 200
        ? `${value.message} (${code})` : `PsyMemory sidecar host request returned HTTP ${response.status}.`
      throw new RuntimeError(message, response.status)
    }
    return value
  }

  async dispose() {
    this.disposed = true
    const child = this.child
    this.child = null
    this.startPromise = null
    this.frameOrigin = null
    this.hostAccess = null
    await this.killTree(child).catch(error => {
      this.logger?.warn?.('Could not stop PsyMemory sidecar: %s', redact(error?.message ?? error))
    })
  }
}
