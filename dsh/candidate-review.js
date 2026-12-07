import { createHash, randomBytes } from 'node:crypto'
import { authoritativeUserMessageText } from './conversation-capture.js'

const REVIEW_CODE = /^PM-[A-Z0-9]{8}$/u

function fingerprint(value) {
  return createHash('sha256').update(String(value), 'utf8').digest('hex')
}

function idempotencyKey(challenge, eventSeq, decision) {
  return `dsh-review:${fingerprint(JSON.stringify([
    challenge.sessionId,
    eventSeq,
    challenge.candidateId,
    challenge.expectedUpdatedAt,
    decision.action,
    decision.editedClaim ?? null,
  ]))}`
}

export function parseReviewCommand(text, code) {
  if (typeof text !== 'string' || !REVIEW_CODE.test(code)) return null
  const normalized = text.trim()
  if (normalized === `确认 ${code}`) return { action: 'confirm' }
  if (normalized === `拒绝 ${code}`) return { action: 'reject' }
  const prefix = `修正 ${code} 为：`
  if (!normalized.startsWith(prefix)) return null
  const editedClaim = normalized.slice(prefix.length).trim()
  if (!editedClaim || editedClaim.length > 20_000 || /PM-[A-Z0-9]{8}/u.test(editedClaim)) return null
  return { action: 'correct', editedClaim }
}

export class CandidateReviewCoordinator {
  constructor(runtime, options = {}) {
    this.runtime = runtime
    this.clock = options.clock ?? Date.now
    this.createCode = options.createCode ?? (() => `PM-${randomBytes(4).toString('hex').toUpperCase()}`)
    this.ttlMs = options.ttlMs ?? 10 * 60 * 1000
    this.challenges = new Map()
  }

  async present(session, candidateId) {
    if (typeof candidateId !== 'string' || !candidateId.trim()) {
      throw new TypeError('Candidate id is required.')
    }
    this.#cleanup()
    const config = await this.runtime.getOrganizeConfig()
    if (typeof config?.store_id !== 'string' || !config.store_id) {
      throw new Error('The active PsyMemory store is unavailable.')
    }
    const snapshot = await this.runtime.getReviewCandidate(candidateId, config.store_id)
    if (
      snapshot.store_id !== config.store_id || snapshot.candidate_id !== candidateId ||
      typeof snapshot.expected_updated_at !== 'string' || typeof snapshot.proposal !== 'string'
    ) {
      throw new Error('PsyMemory returned an invalid candidate snapshot.')
    }
    const existing = [...this.challenges.values()].find(item =>
      item.sessionId === session.id && item.storeId === snapshot.store_id &&
      item.candidateId === candidateId && item.expectedUpdatedAt === snapshot.expected_updated_at &&
      item.proposalHash === fingerprint(snapshot.proposal))
    let code = existing?.code
    if (!code) {
      do code = this.createCode()
      while (!REVIEW_CODE.test(code) || this.challenges.has(code))
    }
    const events = session.snapshotEvents()
    const presentedThroughSeq = existing?.presentedThroughSeq ?? events.at(-1)?.seq ?? -1
    const expiresAt = existing?.expiresAt ?? this.clock() + this.ttlMs
    this.challenges.set(code, {
      code,
      sessionId: session.id,
      storeId: snapshot.store_id,
      candidateId: snapshot.candidate_id,
      expectedUpdatedAt: snapshot.expected_updated_at,
      proposalHash: fingerprint(snapshot.proposal),
      presentedThroughSeq,
      expiresAt,
    })
    return {
      candidate_id: snapshot.candidate_id,
      candidate_version: snapshot.expected_updated_at,
      proposal: snapshot.proposal,
      review_code: code,
      expires_at_ms: expiresAt,
      response_guidance: 'Present the result plainly. Interpret a later natural user correction or rejection with this review_code; do not ask the user to copy a command. Automatic publication is not human confirmation.',
    }
  }

  async apply(session, code, interpretedDecision = undefined) {
    this.#cleanup()
    if (typeof code !== 'string' || !REVIEW_CODE.test(code)) {
      throw new TypeError('Review code is invalid.')
    }
    const challenge = this.challenges.get(code)
    if (!challenge || challenge.sessionId !== session.id) {
      throw new Error('Review code is missing, expired, or belongs to another conversation.')
    }
    const latest = session.snapshotEvents().toReversed().find(event => authoritativeUserMessageText(event))
    if (!latest || latest.seq <= challenge.presentedThroughSeq) {
      throw new Error('A new direct user message is required after candidate presentation.')
    }
    let decision = parseReviewCommand(authoritativeUserMessageText(latest), code)
    if (!decision && interpretedDecision && ['reject', 'correct'].includes(interpretedDecision.action)) {
      const editedClaim = interpretedDecision.editedClaim
      if (interpretedDecision.action === 'correct' && (typeof editedClaim !== 'string' || !editedClaim.trim() || editedClaim.length > 20000)) {
        throw new Error('Correction requires a complete statement grounded in the latest user response.')
      }
      decision = { action: interpretedDecision.action, ...(editedClaim === undefined ? {} : { editedClaim: editedClaim.trim() }) }
    }
    if (!decision) {
      throw new Error('Interpret the user correction or rejection and bind it to the presented result.')
    }
    const config = await this.runtime.getOrganizeConfig()
    if (config?.store_id !== challenge.storeId) {
      this.challenges.delete(code)
      throw new Error('The active PsyMemory store changed after candidate presentation.')
    }
    let current
    try {
      current = await this.runtime.getReviewCandidate(challenge.candidateId, challenge.storeId)
    } catch (error) {
      this.challenges.delete(code)
      throw new Error('The candidate is no longer pending; present the current review state again.', { cause: error })
    }
    if (
      current.store_id !== challenge.storeId || current.candidate_id !== challenge.candidateId ||
      current.expected_updated_at !== challenge.expectedUpdatedAt ||
      fingerprint(current.proposal) !== challenge.proposalHash
    ) {
      this.challenges.delete(code)
      throw new Error('The candidate changed after presentation; present the current version again.')
    }
    const payload = {
      store_id: challenge.storeId,
      action: decision.action,
      expected_updated_at: challenge.expectedUpdatedAt,
      idempotency_key: idempotencyKey(challenge, latest.seq, decision),
      ...(decision.editedClaim === undefined ? {} : { edited_claim: decision.editedClaim }),
    }
    const result = await this.runtime.reviewCandidate(challenge.candidateId, payload)
    this.challenges.delete(code)
    return result
  }

  #cleanup() {
    const now = this.clock()
    for (const [code, challenge] of this.challenges) {
      if (challenge.expiresAt <= now) this.challenges.delete(code)
    }
  }
}
