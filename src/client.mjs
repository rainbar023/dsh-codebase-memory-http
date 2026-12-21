const DEFAULT_TIMEOUT_MS = 30_000
const PROTOCOL_VERSION = '2025-03-26'

function errorMessage(value, fallback) {
  return typeof value?.message === 'string' && value.message
    ? value.message
    : fallback
}

async function readJsonRpcResponse(response) {
  if (response.status === 202 || response.status === 204) return null

  const body = await response.text()
  if (!body.trim()) return null

  const contentType = response.headers.get('content-type') || ''
  if (contentType.includes('text/event-stream')) {
    const data = body
      .split(/\r?\n/)
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trim())
      .filter(Boolean)
      .at(-1)
    return data ? JSON.parse(data) : null
  }

  return JSON.parse(body)
}

export class CodebaseMemoryHttpClient {
  constructor({ httpUrl, requestTimeoutMs = DEFAULT_TIMEOUT_MS, fetchImpl = globalThis.fetch } = {}) {
    if (!httpUrl) throw new TypeError('httpUrl is required')
    if (typeof fetchImpl !== 'function') throw new TypeError('fetch is not available')
    if (!Number.isFinite(requestTimeoutMs) || requestTimeoutMs <= 0) {
      throw new TypeError('requestTimeoutMs must be a positive number')
    }

    this.httpUrl = httpUrl
    this.requestTimeoutMs = requestTimeoutMs
    this.fetch = fetchImpl
    this.nextId = 1
    this.sessionId = null
    this.startPromise = null
    this.disposed = false
  }

  async request(payload, { signal, sessionId = this.sessionId } = {}) {
    if (this.disposed) throw new Error('Codebase Memory HTTP client is disposed')

    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(new Error('MCP HTTP request timed out')), this.requestTimeoutMs)
    const relayAbort = () => controller.abort(signal?.reason)
    signal?.addEventListener('abort', relayAbort, { once: true })
    if (signal?.aborted) relayAbort()

    const headers = {
      Accept: 'application/json, text/event-stream',
      'Content-Type': 'application/json',
    }
    if (sessionId) headers['Mcp-Session-Id'] = sessionId

    try {
      const response = await this.fetch(this.httpUrl, {
        method: 'POST',
        headers,
        body: JSON.stringify(payload),
        signal: controller.signal,
      })
      if (!response.ok && response.status !== 202) {
        const detail = (await response.text()).replace(/\s+/g, ' ').trim().slice(0, 500)
        const stage = payload.method === 'tools/call'
          ? `tools/call ${payload.params?.name || ''}`
          : payload.method
        const error = new Error(`MCP HTTP ${stage} failed with status ${response.status}${detail ? `: ${detail}` : ''}`)
        error.status = response.status
        throw error
      }

      const returnedSession = response.headers.get('mcp-session-id')
      if (returnedSession) this.sessionId = returnedSession
      const result = await readJsonRpcResponse(response)
      if (result?.error) throw new Error(errorMessage(result.error, 'MCP JSON-RPC request failed'))
      return result?.result ?? null
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', relayAbort)
    }
  }

  async connect() {
    if (this.disposed) throw new Error('Codebase Memory HTTP client is disposed')
    if (this.startPromise) return this.startPromise
    if (this.sessionId) return

    this.startPromise = (async () => {
      const initialized = await this.request({
        jsonrpc: '2.0',
        id: this.nextId++,
        method: 'initialize',
        params: {
          protocolVersion: PROTOCOL_VERSION,
          capabilities: {},
          clientInfo: { name: 'dsh-codebase-memory-http', version: '0.1.3' },
        },
      }, { sessionId: null })
      if (!initialized?.serverInfo) throw new Error('MCP initialize returned no serverInfo')

      await this.request({
        jsonrpc: '2.0',
        method: 'notifications/initialized',
        params: {},
      })
    })().catch((error) => {
      this.sessionId = null
      throw error
    }).finally(() => {
      this.startPromise = null
    })

    return this.startPromise
  }

  async callTool(name, args = {}, signal) {
    await this.connect()
    const sessionId = this.sessionId
    const payload = {
      jsonrpc: '2.0',
      id: this.nextId++,
      method: 'tools/call',
      params: { name, arguments: args },
    }
    let result
    try {
      result = await this.request(payload, { signal, sessionId })
    } catch (error) {
      // A missing session means the server rejected the call before executing it.
      if (error.status !== 404 || !sessionId) throw error
      if (this.sessionId === sessionId) this.sessionId = null
      await this.connect()
      result = await this.request(payload, { signal })
    }

    if (result?.isError) {
      const text = (result.content || [])
        .filter((item) => item.type === 'text')
        .map((item) => item.text || '')
        .join('\n')
      throw new Error(text || `Codebase Memory tool failed: ${name}`)
    }
    return result
  }

  async dispose() {
    if (this.disposed) return
    this.disposed = true
    if (!this.sessionId) return

    try {
      await this.fetch(this.httpUrl, {
        method: 'DELETE',
        headers: { 'Mcp-Session-Id': this.sessionId },
        signal: AbortSignal.timeout(this.requestTimeoutMs),
      })
    } catch {
      // The server may not support optional session deletion.
    } finally {
      this.sessionId = null
    }
  }
}
