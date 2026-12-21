import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

function textBlocks(text) {
  return [{ type: 'text', text: String(text ?? '') }]
}

function renderText(value, fallback) {
  if (value?.degraded) return textBlocks(`Code Intelligence Degraded: ${value.message || 'Service unavailable'}`)
  return textBlocks(value?.raw || value?.overview || value?.snippet || value?.results || value?.message || fallback)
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
        render: (_args, value) => renderText(value, 'No projects indexed.'),
      },
      async execute(_args, exec) {
        const result = await client.callTool('list_projects', {}, exec?.signal)
        return { ok: true, raw: result.content?.map((item) => item.text || '').join('\n') || '' }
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
        render: (_args, value) => renderText(value, '未返回索引状态。'),
      },
      async execute(args, exec) {
        const result = await client.callTool('index_status', {
          project: args.project,
          diagnostics: 'summary',
          format: 'tree',
        }, exec?.signal)
        return { ok: true, raw: result.content?.map((item) => item.text || '').join('\n') || '' }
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
        render: (_args, value) => renderText(value, 'No matching symbols found.'),
      },
      async execute(args, exec) {
        const result = await client.callTool('search_graph', {
          ...projectArgs(args),
          name_pattern: args.name_pattern || '',
          label: args.label || '',
          file_pattern: args.file_path_pattern || '',
          limit: args.limit || 50,
        }, exec?.signal)
        return { ok: true, raw: result.content?.map((item) => item.text || '').join('\n') || '' }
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
        render: (_args, value) => renderText(value, 'No snippet available.'),
      },
      async execute(args, exec) {
        const result = await client.callTool('get_code_snippet', {
          ...projectArgs(args),
          qualified_name: args.qualified_name,
          source_mode: args.source_mode || 'auto',
          start_line: args.start_line,
          max_lines: args.max_lines,
        }, exec?.signal)
        return { ok: true, snippet: result.content?.map((item) => item.text || '').join('\n') || '' }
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
        render: (_args, value) => renderText(value, 'No call paths found.'),
      },
      async execute(args, exec) {
        const result = await client.callTool('trace_path', {
          ...projectArgs(args),
          function_name: args.symbol,
          direction: args.direction || 'both',
          depth: args.max_depth || 3,
        }, exec?.signal)
        return { ok: true, raw: result.content?.map((item) => item.text || '').join('\n') || '' }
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
        render: (_args, value) => renderText(value, 'No architectural summary available.'),
      },
      async execute(args, exec) {
        const result = await client.callTool('get_architecture', {
          ...projectArgs(args),
          path: args.directory || '',
          aspects: args.aspects || ['overview'],
        }, exec?.signal)
        return { ok: true, overview: result.content?.map((item) => item.text || '').join('\n') || '' }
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
        render: (_args, value) => renderText(value, 'No matches found.'),
      },
      async execute(args, exec) {
        const result = await client.callTool('search_code', {
          ...projectArgs(args),
          pattern: args.query,
          regex: args.regex ?? false,
          file_pattern: args.file_pattern || '',
          limit: args.limit || 50,
        }, exec?.signal)
        return { ok: true, results: result.content?.map((item) => item.text || '').join('\n') || '' }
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
