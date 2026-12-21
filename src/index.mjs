import { createRequire } from 'node:module'
import { CodebaseMemoryHttpClient } from './client.mjs'
import { registerTools } from './tools.mjs'

const require = createRequire(import.meta.url)
const DEFAULT_HTTP_URL = 'http://127.0.0.1:8765/mcp'

let Schema
try {
  Schema = require('@deepseek-ai/schemastery')
} catch {
  throw new Error('@deepseek-ai/schemastery is required to load this DSH plugin')
}

export const name = 'codebase-memory-http'
export const inject = ['tools']
export const Config = Schema.object({
  httpUrl: Schema.string().default(DEFAULT_HTTP_URL).description('MCP Streamable HTTP 端点地址。'),
  requestTimeoutMs: Schema.number().default(30_000).description('每次 MCP HTTP 请求的超时时间。'),
})

export function apply(ctx, config = {}) {
  const logger = ctx.logger?.('codebase-memory-http') || console
  const client = new CodebaseMemoryHttpClient({
    httpUrl: config.httpUrl || DEFAULT_HTTP_URL,
    requestTimeoutMs: config.requestTimeoutMs || 30_000,
  })

  const names = registerTools(ctx, client)
  logger.info?.(`[codebase-memory-http] registered tools: ${names.join(', ')}`)

  if (typeof ctx.effect === 'function') {
    ctx.effect(() => () => {
      void client.dispose()
    }, 'codebase-memory-http: client lifecycle')
  }

  return client
}

