# DSH Codebase Memory HTTP 插件

此插件将 DeepSeek Harness 的六个 `cbm_*` 工具连接到已有的 Codebase Memory MCP Streamable HTTP 服务。默认地址为 `http://127.0.0.1:8765/mcp`，与本机 Codex 使用同一个服务和索引。

## 安装

在 DSH profile 中安装 GitHub 仓库：

```powershell
pnpm add github:rainbar023/dsh-codebase-memory-http
```

插件会通过 `cordis.patch.yml` 加入 profile。HTTP 地址可在 profile 的 `cordis.patch.yml` 中配置：

```yaml
- id: codebase-memory-http
  name: '@rainbar023/dsh-codebase-memory-http'
  config:
    httpUrl: http://127.0.0.1:8765/mcp
    requestTimeoutMs: 30000
```

默认地址已经指向本机转接服务，因此通常无需重复配置。

## 工具

- `cbm_projects` 列出索引项目
- `cbm_search` 搜索知识图谱符号
- `cbm_snippet` 读取符号源码
- `cbm_trace` 查询调用关系
- `cbm_arch` 获取架构摘要
- `cbm_search_code` 搜索索引源码文本

客户端为每个插件实例维护独立的 MCP 会话，使用 Node.js 内置 `fetch`，不需要额外运行时依赖。

## 开发验证

```powershell
npm test
npm run pack:check
```
