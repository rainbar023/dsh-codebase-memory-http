import assert from 'node:assert/strict'
import test from 'node:test'
import { createToolDefinitions } from '../src/tools.mjs'

function tools() {
  const calls = []
  const definitions = createToolDefinitions({
    async callTool(name, args) {
      calls.push({ name, args })
      return { content: [{ type: 'text', text: 'ok' }] }
    },
  })
  return { calls, definitions, get: name => definitions.find(tool => tool.name === name) }
}

test('forwards full source mode to upstream snippets', async () => {
  const { get, calls } = tools()
  await get('cbm_snippet').execute({ project: 'test', qualified_name: 'test.fn', source_mode: 'full', max_lines: 100 }, {})
  assert.equal(calls[0].args.source_mode, 'full')
  assert.equal(calls[0].args.max_lines, 100)
})

test('forwards explicit regex and glob filters to source search', async () => {
  const { get, calls } = tools()
  await get('cbm_search_code').execute({ project: 'test', query: 'foo.*bar', regex: true, file_pattern: '**/*.ts' }, {})
  assert.equal(calls[0].args.regex, true)
  assert.equal(calls[0].args.file_pattern, '**/*.ts')
})

test('architecture uses supported aspects and omits unsupported depth', async () => {
  const { get, calls } = tools()
  await get('cbm_arch').execute({ project: 'test', directory: 'src/utils', aspects: ['file_tree'], depth: 5 }, {})
  assert.deepEqual(calls[0].args.aspects, ['file_tree'])
  assert.equal(calls[0].args.path, 'src/utils')
  assert.equal('depth' in calls[0].args, false)
  assert.equal('depth' in get('cbm_arch').parameters, false)
})

test('requires a project for all upstream project tools', () => {
  for (const definition of tools().definitions.filter(tool => tool.name !== 'cbm_projects')) {
    assert.equal(definition.parameters.project.required, true, definition.name)
  }
})
