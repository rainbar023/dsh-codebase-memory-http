# DSH Codebase Memory HTTP 插件

此插件将 DeepSeek Harness 的六个 `cbm_*` 工具连接到已有的 Codebase Memory MCP Streamable HTTP 服务。默认地址为 `http://127.0.0.1:8765/mcp`，与本机 Codex 使用同一个服务和索引。

插件卡片说明：为 DeepSeek Harness 连接 Codebase Memory MCP HTTP 服务，提供项目列表、符号搜索、源码片段和调用链分析工具。

## HTTP 转接服务

仓库包含 `bridge/cbm_http_bridge.py`，可在 MCP 程序仅支持 stdio 的主机上提供 Streamable HTTP 接口。脚本只使用 Python 标准库，并默认监听本机回环地址 `127.0.0.1:8765`。

Windows PowerShell 示例：

```powershell
$env:CBM_EXE = 'C:\Program Files\codebase-memory-mcp\codebase-memory-mcp.exe'
python .\bridge\cbm_http_bridge.py
```

Linux 示例：

```bash
CBM_EXE=/usr/local/bin/codebase-memory-mcp python3 bridge/cbm_http_bridge.py
```

可通过 `CBM_HOST` 和 `CBM_PORT` 修改监听地址和端口。默认只允许本机连接。不要把服务直接绑定到公网或不可信局域网，转接层没有配置身份认证。

健康检查地址为 `http://127.0.0.1:8765/health`。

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
