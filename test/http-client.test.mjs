import assert from 'node:assert/strict'
import test from 'node:test'
import { CodebaseMemoryHttpClient } from '../src/client.mjs'
import { apply } from '../src/index.mjs'
import * as pluginEntry from '../src/index.mjs'

const endpoint = process.env.CBM_HTTP_URL || 'http://127.0.0.1:8765/mcp'

test('exports only the four DSH function-plugin entry values', () => {
  assert.deepEqual(Object.keys(pluginEntry).sort(), ['Config', 'apply', 'inject', 'name'])
})

test('initializes an MCP HTTP session and lists projects', async (t) => {
  const client = new CodebaseMemoryHttpClient({
    httpUrl: endpoint,
    requestTimeoutMs: 10_000,
  })
  t.after(() => client.dispose())

  await client.connect()
  const result = await client.callTool('list_projects', { format: 'json' })
  const text = result.content?.map((item) => item.text || '').join('\n') || ''

  assert.ok(result.structuredContent)
  assert.match(text, /C-Users-rainb-Documents-Codex-2026-12-21-co/)
})

test('calls a graph search tool through the same session', async (t) => {
  const client = new CodebaseMemoryHttpClient({
    httpUrl: endpoint,
    requestTimeoutMs: 10_000,
  })
  t.after(() => client.dispose())

  const result = await client.callTool('search_graph', {
    project: 'C-Users-rainb-Documents-Codex-2026-12-21-co',
    name_pattern: 'CodebaseMemoryHttpClient',
    limit: 5,
    format: 'json',
  })
  const text = result.content?.map((item) => item.text || '').join('\n') || ''

  assert.equal(result.isError, false)
  assert.ok(result.structuredContent)
  assert.match(text, /CodebaseMemoryHttpClient/)
})

test('registers and executes DSH project and search tools', async (t) => {
  const definitions = new Map()
  const cleanups = []
  const ctx = {
    logger: () => ({ info() {}, warn() {} }),
    tools: {
      register(definition) {
        definitions.set(definition.name, definition)
      },
    },
    effect(callback) {
      const cleanup = callback()
      if (typeof cleanup === 'function') cleanups.push(cleanup)
      return cleanup
    },
  }
  const client = apply(ctx, { httpUrl: endpoint, requestTimeoutMs: 10_000 })
  t.after(async () => {
    for (const cleanup of cleanups.reverse()) cleanup()
    await client.dispose()
  })

  assert.equal(definitions.size, 7)
  const projects = await definitions.get('cbm_projects').execute({ reason: 'integration test' }, {})
  assert.match(JSON.stringify(projects.data), /C-Users-rainb-Documents-Codex-2026-12-21-co/)

  const search = await definitions.get('cbm_search').execute({
    project: 'C-Users-rainb-Documents-Codex-2026-12-21-co',
    name_pattern: 'CodebaseMemoryHttpClient',
    limit: 5,
  }, {})
  assert.equal(search.ok, true)
  assert.match(JSON.stringify(search.data), /CodebaseMemoryHttpClient/)
})

// The bridge can restart independently of a long-lived DSH plugin instance.
test('reconnects once after an expired HTTP session', async () => {
  const calls = []
  let initializations = 0
  let toolCalls = 0
  const client = new CodebaseMemoryHttpClient({
    httpUrl: 'http://test/mcp',
    async fetchImpl(_url, options) {
      const payload = JSON.parse(options.body)
      calls.push(payload.method)
      if (payload.method === 'initialize') {
        initializations++
        return new Response(JSON.stringify({ result: { serverInfo: { name: 'test' } } }), {
          headers: { 'Mcp-Session-Id': `session-${initializations}` },
        })
      }
      if (payload.method === 'notifications/initialized') return new Response(null, { status: 202 })
      toolCalls++
      if (toolCalls === 1) return new Response(null, { status: 404 })
      assert.equal(options.headers['Mcp-Session-Id'], 'session-2')
      return new Response(JSON.stringify({ result: { content: [{ type: 'text', text: 'ok' }] } }))
    },
  })
  const result = await client.callTool('list_projects')
  assert.equal(result.content[0].text, 'ok')
  assert.equal(initializations, 2)
  assert.equal(toolCalls, 2)
  assert.equal(calls.length, 6)
})

test('does not retry uncertain upstream failures', async () => {
  let toolCalls = 0
  const client = new CodebaseMemoryHttpClient({
    httpUrl: 'http://test/mcp',
    async fetchImpl(_url, options) {
      const payload = JSON.parse(options.body)
      if (payload.method === 'initialize') {
        return new Response(JSON.stringify({ result: { serverInfo: { name: 'test' } } }), {
          headers: { 'Mcp-Session-Id': 'session-1' },
        })
      }
      if (payload.method === 'notifications/initialized') return new Response(null, { status: 202 })
      toolCalls++
      return new Response(null, { status: 502 })
    },
  })
  await assert.rejects(client.callTool('list_projects'), /502/)
  assert.equal(toolCalls, 1)
})


test('includes the request stage and response detail for HTTP failures without retrying', async () => {
  let requests = 0
  const client = new CodebaseMemoryHttpClient({
    httpUrl: 'http://test/mcp',
    async fetchImpl() {
      requests++
      return new Response("Unsupported method ('PATCH')", { status: 501 })
    },
  })
  await assert.rejects(client.connect(), (error) => {
    assert.equal(error.status, 501)
    assert.match(error.message, /initialize/)
    assert.match(error.message, /Unsupported method/)
    return true
  })
  assert.equal(requests, 1)
})

test('exposes index status without performing index writes', async () => {
  const { createToolDefinitions } = await import('../src/tools.mjs')
  const calls = []
  const definitions = createToolDefinitions({
    async callTool(name, args, signal) {
      calls.push({ name, args, signal })
      return { content: [{ type: 'text', text: 'indexed_at: old; watched: false' }] }
    },
  })
  const status = definitions.find((item) => item.name === 'cbm_status')
  assert.ok(status)
  const result = await status.execute({ project: 'E-plarg-admin' }, {})
  assert.match(result.data.text, /watched: false/)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].name, 'index_status')
  assert.equal(calls[0].args.project, 'E-plarg-admin')
  assert.equal(calls[0].args.format, 'json')
})
