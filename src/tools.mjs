import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

function textBlocks(text) {
  return [{ type: 'text', text: String(text ?? '') }]
}

function structuredValue(result) {
  if (result?.structuredContent !== undefined && result.structuredContent !== null) {
    return result.structuredContent
  }

  const content = Array.isArray(result?.content) ? result.content : []
  const textBlocks = content.filter((item) => item?.type === 'text').map((item) => item.text || '')
  if (content.length === 1 && textBlocks.length === 1) {
    try {
      return JSON.parse(textBlocks[0])
    } catch {
      return { text: textBlocks[0] }
    }
  }

  return content.length ? { content } : {}
}

function jsonResult(result) {
  return { ok: true, data: structuredValue(result) }
}

function errorResult(error, details = {}) {
  const message = error instanceof Error ? error.message : String(error ?? 'Unknown error')
  return { ok: false, error: message, ...details }
}

async function callJsonTool(client, name, args, signal) {
  try {
    return jsonResult(await client.callTool(name, args, signal))
  } catch (error) {
    if (signal?.aborted || error?.name === 'AbortError') throw error
    return errorResult(error)
  }
}

function symbolNamePattern(qualifiedName) {
  const symbolName = String(qualifiedName || '').split('.').at(-1)
  if (!symbolName) return ''
  return `^${symbolName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`
}

function qualifiedNameCandidates(result) {
  const value = structuredValue(result)
  const names = new Set()

  const addRows = (rows, prefix = '') => {
    if (!Array.isArray(rows)) return
    for (const row of rows) {
      if (row && typeof row === 'object' && !Array.isArray(row)) {
        let hasQualifiedName = false
        for (const key of ['qualified_name', 'qn']) {
          if (typeof row[key] === 'string' && row[key]) {
            names.add(row[key])
            hasQualifiedName = true
          }
        }
        if (hasQualifiedName) continue
        if (typeof row.name === 'string' && row.name) {
          names.add(prefix ? `${prefix}.${row.name}` : row.name)
        }
      } else {
        const name = Array.isArray(row) ? row[0] : row
        if (typeof name === 'string' && name) names.add(prefix ? `${prefix}.${name}` : name)
      }
    }
  }

  if (!value || typeof value !== 'object') return names
  for (const key of ['qualified_name', 'qn']) {
    if (typeof value[key] === 'string' && value[key]) names.add(value[key])
  }
  if (Array.isArray(value.groups)) {
    for (const group of value.groups) {
      if (group && typeof group === 'object') addRows(group.rows, group.qn_prefix || '')
    }
  }
  addRows(value.rows, value.qn_prefix || '')
  addRows(value.results)
  addRows(value.matches)
  return names
}

function symbolNotFound(error) {
  const message = error instanceof Error ? error.message : String(error ?? '')
  return /\bsymbol not found\b/i.test(message)
}

function renderJson(_args, value) {
  const rendered = value?.degraded
    ? { ok: false, error: value.message || 'Service unavailable' }
    : value ?? {}
  return textBlocks(JSON.stringify(rendered, null, 2))
}

function projectArgs(args) {
  return args.project ? { project: args.project } : {}
}

export function createToolDefinitions(client) {
  return [
    {
      name: 'cbm_projects',
      description: 'List all projects indexed by Codebase Memory.',
      parameters: {
        reason: { type: 'string', required: true, description: 'Brief reason for the lookup.' },
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: renderJson,
      },
      async execute(_args, exec) {
        return callJsonTool(client, 'list_projects', { format: 'json' }, exec?.signal)
      },
      presentCall: (args) => ({ card: 'generic', title: 'Code Projects', kind: 'read', rawInput: args?.reason }),
    },
    {
      name: 'cbm_status',
      description: '只读检查项目索引时间、覆盖诊断、文档链接和自动监听状态。分析项目之前先检查此状态，再与当前 Git HEAD 和源码核对。ready 仅表示索引可查询，不能据此认定它已同步当前工作区。',
      parameters: {
        project: { type: 'string', required: true, description: '索引项目名称，例如 E-plarg-admin。' },
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: renderJson,
      },
      async execute(args, exec) {
        return callJsonTool(client, 'index_status', {
          project: args.project,
          diagnostics: 'summary',
          format: 'json',
        }, exec?.signal)
      },
      presentCall: (args) => ({ card: 'generic', title: '索引状态', kind: 'read', rawInput: args?.project }),
    },
    {
      name: 'cbm_search',
      description: 'Search the knowledge graph for symbols, functions, classes, or files.',
      parameters: {
        name_pattern: { type: 'string', description: 'Regex or substring for symbol names.' },
        label: { type: 'string', description: 'Optional graph label such as Function, Class, Interface, or File.' },
        file_path_pattern: { type: 'string', description: 'Optional regex for file paths.' },
        project: { type: 'string', required: true, description: '索引项目名称，先用 cbm_projects 获取。' },
        limit: { type: 'number', description: 'Maximum number of results.' },
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: renderJson,
      },
      async execute(args, exec) {
        return callJsonTool(client, 'search_graph', {
          ...projectArgs(args),
          name_pattern: args.name_pattern || '',
          label: args.label || '',
          file_pattern: args.file_path_pattern || '',
          limit: args.limit || 50,
          format: 'json',
        }, exec?.signal)
      },
      presentCall: (args) => ({ card: 'generic', title: 'Code Search', kind: 'read', rawInput: args?.name_pattern || 'all' }),
    },
    {
      name: 'cbm_snippet',
      description: '读取索引中的符号片段。source_mode=outline、content_verified=false 或 store_generation=legacy 时仅用于定位签名和行号，具体实现必须用文件 read 核实。',
      parameters: {
        qualified_name: { type: 'string', required: true, description: 'Fully qualified symbol name.' },
        project: { type: 'string', required: true, description: '索引项目名称，先用 cbm_projects 获取。' },
        start_line: { type: 'number', description: 'Optional starting line.' },
        max_lines: { type: 'number', description: '最大返回行数，范围为 1 到 500。' },
        source_mode: { type: 'string', description: 'auto、full 或 outline，默认 auto。读取实现可指定 full。' },
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: renderJson,
      },
      async execute(args, exec) {
        const snippetArgs = {
          ...projectArgs(args),
          qualified_name: args.qualified_name,
          source_mode: args.source_mode || 'auto',
          ...(args.start_line === undefined ? {} : { start_line: args.start_line }),
          ...(args.max_lines === undefined ? {} : { max_lines: args.max_lines }),
          format: 'json',
        }
        try {
          return jsonResult(await client.callTool('get_code_snippet', snippetArgs, exec?.signal))
        } catch (error) {
          if (exec?.signal?.aborted || error?.name === 'AbortError') throw error
          if (!symbolNotFound(error)) return errorResult(error)

          const namePattern = symbolNamePattern(args.qualified_name)
          if (!namePattern) return errorResult(error)
          let candidates
          try {
            const searchResult = await client.callTool('search_graph', {
              project: args.project,
              name_pattern: namePattern,
              limit: 20,
              format: 'json',
            }, exec?.signal)
            candidates = [...qualifiedNameCandidates(searchResult)]
          } catch (searchError) {
            if (exec?.signal?.aborted || searchError?.name === 'AbortError') throw searchError
            return errorResult(error, { lookup_error: searchError instanceof Error ? searchError.message : String(searchError) })
          }

          if (candidates.length !== 1) {
            return errorResult(error, { candidates })
          }

          const resolvedQualifiedName = candidates[0]
          try {
            const result = await client.callTool('get_code_snippet', {
              ...snippetArgs,
              qualified_name: resolvedQualifiedName,
            }, exec?.signal)
            return { ...jsonResult(result), resolved_qualified_name: resolvedQualifiedName }
          } catch (retryError) {
            if (exec?.signal?.aborted || retryError?.name === 'AbortError') throw retryError
            return errorResult(retryError, { attempted_qualified_name: resolvedQualifiedName })
          }
        }
      },
      presentCall: (args) => ({ card: 'generic', title: 'Code Snippet', kind: 'read', rawInput: args?.qualified_name }),
    },
    {
      name: 'cbm_trace',
      description: '查询符号的调用路径。调用图可能漏边，callers_total=0 仅表示未索引到调用方。影响面分析必须结合源码引用搜索和文件 read，不得据此断言无人调用。',
      parameters: {
        symbol: { type: 'string', required: true, description: 'Function or symbol to trace.' },
        direction: { type: 'string', description: 'inbound, outbound, or both.' },
        max_depth: { type: 'number', description: 'Maximum graph traversal depth.' },
        project: { type: 'string', required: true, description: '索引项目名称，先用 cbm_projects 获取。' },
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: renderJson,
      },
      async execute(args, exec) {
        return callJsonTool(client, 'trace_path', {
          ...projectArgs(args),
          function_name: args.symbol,
          direction: args.direction || 'both',
          depth: args.max_depth || 3,
          format: 'json',
        }, exec?.signal)
      },
      presentCall: (args) => ({ card: 'generic', title: 'Code Call Trace', kind: 'read', rawInput: args?.symbol }),
    },
    {
      name: 'cbm_arch',
      description: 'Get an architectural summary for an indexed project or directory.',
      parameters: {
        directory: { type: 'string', description: 'Optional directory relative to the project root.' },
        aspects: { type: 'array', items: { type: 'string' }, description: '分析内容，例如 overview、file_tree、routes、dependencies。' },
        project: { type: 'string', required: true, description: '索引项目名称，先用 cbm_projects 获取。' },
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: renderJson,
      },
      async execute(args, exec) {
        return callJsonTool(client, 'get_architecture', {
          ...projectArgs(args),
          path: args.directory || '',
          aspects: args.aspects || ['overview'],
          format: 'json',
        }, exec?.signal)
      },
      presentCall: (args) => ({ card: 'generic', title: 'Architecture Summary', kind: 'read', rawInput: args?.directory || '' }),
    },
    {
      name: 'cbm_search_code',
      description: 'Search indexed source text by a query or regex.',
      parameters: {
        query: { type: 'string', required: true, description: '搜索文本，regex=true 时按正则表达式解释。' },
        regex: { type: 'boolean', description: '是否启用正则表达式，默认为 false。' },
        file_pattern: { type: 'string', description: 'Optional file path pattern.' },
        limit: { type: 'number', description: 'Maximum number of results.' },
        project: { type: 'string', required: true, description: '索引项目名称，先用 cbm_projects 获取。' },
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: renderJson,
      },
      async execute(args, exec) {
        return callJsonTool(client, 'search_code', {
          ...projectArgs(args),
          pattern: args.query,
          regex: args.regex ?? false,
          file_pattern: args.file_pattern || '',
          limit: args.limit || 50,
          format: 'json',
        }, exec?.signal)
      },
      presentCall: (args) => ({ card: 'generic', title: 'Search Code Text', kind: 'read', rawInput: args?.query }),
    },
  ]
}

export function registerTools(ctx, client) {
  if (!ctx?.tools?.register) throw new Error('DSH tools service is unavailable')

  let defineTool = (spec) => spec
  try {
    const dshTools = requireTools()
    if (typeof dshTools.defineTool === 'function') defineTool = dshTools.defineTool
  } catch {
    // DSH may already accept plain tool definitions.
  }

  const registered = []
  for (const definition of createToolDefinitions(client)) {
    const apply = () => ctx.tools.register(defineTool(definition))
    if (typeof ctx.effect === 'function') ctx.effect(apply, `codebase-memory-http: tool ${definition.name}`)
    else apply()
    registered.push(definition.name)
  }
  return registered
}

function requireTools() {
  return require('@deepseek-ai/dsh-tools')
}
