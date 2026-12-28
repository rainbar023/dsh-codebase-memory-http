import assert from 'node:assert/strict'
import test from 'node:test'
import { createToolDefinitions } from '../src/tools.mjs'

function tools() {
  const calls = []
  const definitions = createToolDefinitions({
    async callTool(name, args) {
      calls.push({ name, args })
      return { structuredContent: { tool: name, args }, content: [{ type: 'text', text: '{"tool":"mock"}' }] }
    },
  })
  return { calls, definitions, get: name => definitions.find(tool => tool.name === name) }
}

test('forwards full source mode to upstream snippets', async () => {
  const { get, calls } = tools()
  const result = await get('cbm_snippet').execute({ project: 'test', qualified_name: 'test.fn', source_mode: 'full', max_lines: 100 }, {})
  assert.equal(calls[0].args.source_mode, 'full')
  assert.equal(calls[0].args.max_lines, 100)
  assert.equal(calls[0].args.format, 'json')
  assert.deepEqual(result.data, { tool: 'get_code_snippet', args: calls[0].args })
})

test('forwards explicit regex and glob filters to source search', async () => {
  const { get, calls } = tools()
  await get('cbm_search_code').execute({ project: 'test', query: 'foo.*bar', regex: true, file_pattern: '**/*.ts' }, {})
  assert.equal(calls[0].args.regex, true)
  assert.equal(calls[0].args.file_pattern, '**/*.ts')
  assert.equal(calls[0].args.format, 'json')
})

test('architecture uses supported aspects and omits unsupported depth', async () => {
  const { get, calls } = tools()
  await get('cbm_arch').execute({ project: 'test', directory: 'src/utils', aspects: ['file_tree'], depth: 5 }, {})
  assert.deepEqual(calls[0].args.aspects, ['file_tree'])
  assert.equal(calls[0].args.path, 'src/utils')
  assert.equal('depth' in calls[0].args, false)
  assert.equal('depth' in get('cbm_arch').parameters, false)
  assert.equal(calls[0].args.format, 'json')
})

test('requires a project for all upstream project tools', () => {
  for (const definition of tools().definitions.filter(tool => tool.name !== 'cbm_projects')) {
    assert.equal(definition.parameters.project.required, true, definition.name)
  }
})

test('every DSH tool renders its JSON result as valid JSON text', async () => {
  const { definitions } = tools()
  for (const definition of definitions) {
    const output = await definition.execute({
      project: 'test',
      reason: 'test',
      symbol: 'test.fn',
      qualified_name: 'test.fn',
      query: 'test',
    }, {})
    const rendered = definition.output.render({}, output)
    assert.equal(rendered[0].type, 'text', definition.name)
    assert.deepEqual(JSON.parse(rendered[0].text), output, definition.name)
  }
})

test('snippet lookup discovers and retries one exact qualified-name candidate', async () => {
  const calls = []
  let snippetCalls = 0
  const definitions = createToolDefinitions({
    async callTool(name, args) {
      calls.push({ name, args })
      if (name === 'get_code_snippet' && snippetCalls++ === 0) {
        throw new Error('symbol not found. Use search_graph first.')
      }
      if (name === 'search_graph') {
        return {
          structuredContent: {
            groups: [{
              qn_prefix: 'demo.package',
              rows: [['TargetClass', 'Class', '10-20', 0, 0]],
            }],
          },
        }
      }
      return { structuredContent: { snippet: 'class TargetClass {}' } }
    },
  })

  const result = await definitions.find(tool => tool.name === 'cbm_snippet').execute({
    project: 'demo',
    qualified_name: 'stale.TargetClass',
    source_mode: 'full',
  }, {})

  assert.deepEqual(calls.map(call => call.name), ['get_code_snippet', 'search_graph', 'get_code_snippet'])
  assert.equal(calls[1].args.name_pattern, '^TargetClass$')
  assert.equal(calls[1].args.format, 'json')
  assert.equal(calls[2].args.qualified_name, 'demo.package.TargetClass')
  assert.equal(calls[2].args.source_mode, 'full')
  assert.deepEqual(result, {
    ok: true,
    data: { snippet: 'class TargetClass {}' },
    resolved_qualified_name: 'demo.package.TargetClass',
  })
})

test('snippet lookup leaves ambiguous symbols unresolved and returns JSON details', async () => {
  const definitions = createToolDefinitions({
    async callTool(name) {
      if (name === 'get_code_snippet') throw new Error('symbol not found')
      return {
        structuredContent: {
          groups: [
            { qn_prefix: 'demo.one', rows: [['TargetClass', 'Class', '1-2', 0, 0]] },
            { qn_prefix: 'demo.two', rows: [['TargetClass', 'Class', '3-4', 0, 0]] },
          ],
        },
      }
    },
  })

  const snippet = definitions.find(tool => tool.name === 'cbm_snippet')
  const result = await snippet.execute({ project: 'demo', qualified_name: 'stale.TargetClass' }, {})
  const rendered = snippet.output.render({}, result)

  assert.equal(result.ok, false)
  assert.deepEqual(result.candidates.sort(), ['demo.one.TargetClass', 'demo.two.TargetClass'])
  assert.deepEqual(JSON.parse(rendered[0].text), result)
})

test('all DSH tools render upstream failures as JSON objects', async () => {
  const definitions = createToolDefinitions({
    async callTool() {
      throw new Error('upstream unavailable')
    },
  })
  for (const definition of definitions) {
    const result = await definition.execute({
      project: 'demo',
      reason: 'test',
      symbol: 'demo.fn',
      qualified_name: 'demo.fn',
      query: 'test',
    }, {})
    const rendered = definition.output.render({}, result)
    assert.deepEqual(JSON.parse(rendered[0].text), result, definition.name)
    assert.equal(result.ok, false, definition.name)
  }
})
