# DSH Codebase Memory HTTP 插件与转接层

此仓库包含两部分：

- DeepSeek Harness 插件，将六个 `cbm_*` 工具连接到 Codebase Memory MCP 的 Streamable HTTP 服务。
- Python HTTP 转接层，在 `codebase-memory-mcp` 只支持 stdio 的主机上提供 HTTP 接口。

默认 HTTP 地址为 `http://127.0.0.1:8765/mcp`。插件和转接层可以配合本机 Codex 使用同一个 Codebase Memory MCP 服务和索引。

## 新电脑安装

新电脑需要准备以下环境：

- DeepSeek Harness
- Node.js 18 或更高版本
- pnpm
- Python 3.10 或更高版本
- 可执行的 `codebase-memory-mcp`

### 1. 确认 Codebase Memory MCP

先确认新电脑已经安装 Codebase Memory MCP，并找到可执行文件路径。

Windows PowerShell 示例：

```powershell
$env:CBM_EXE = 'C:\Program Files\codebase-memory-mcp\codebase-memory-mcp.exe'
```

如果 `codebase-memory-mcp` 已经加入系统 `PATH`，可以省略 `CBM_EXE`。

转接层会启动这个程序，并使用它已有的本地索引。它不会自动复制另一台电脑上的索引数据。

### 2. 启动 HTTP 转接层

在仓库目录执行：

```powershell
python .\bridge\cbm_http_bridge.py
```

Linux 示例：

```bash
python3 bridge/cbm_http_bridge.py
```

默认监听 `127.0.0.1:8765`。启动后可以检查：

```powershell
Invoke-WebRequest http://127.0.0.1:8765/health
```

如果需要修改监听地址或端口，可以设置：

```powershell
$env:CBM_HOST = '127.0.0.1'
$env:CBM_PORT = '8765'
```

当前转接层没有身份认证。除非已经配置认证和 HTTPS，否则不要绑定到公网或不可信网络。

### 3. 在 DSH 中安装插件

在 DSH profile 目录执行：

```powershell
pnpm add github:rainbar023/dsh-codebase-memory-http
```

插件会通过仓库中的 `cordis.patch.yml` 自动加入 DSH profile。默认地址已经是：

```text
http://127.0.0.1:8765/mcp
```

如果转接层使用了其他地址，可以在 profile 的 `cordis.patch.yml` 中设置：

```yaml
- id: codebase-memory-http
  name: '@rainbar023/dsh-codebase-memory-http'
  config:
    httpUrl: http://127.0.0.1:8765/mcp
    requestTimeoutMs: 30000
```

安装完成后重启 DeepSeek Harness，让它重新加载插件。

## 直接让 AI 安装

如果 AI 具备新电脑的命令行、文件系统和 DSH 配置访问权限，可以直接让它按本 README 完成安装。例如：

```text
请按照 https://github.com/rainbar023/dsh-codebase-memory-http 的 README，
在这台电脑上安装并配置 DSH Codebase Memory HTTP 插件。

请先检查 Node.js、pnpm、Python 和 codebase-memory-mcp 是否可用，
确认 codebase-memory-mcp 的实际路径后再启动 HTTP 转接层。
将转接层保持在 127.0.0.1:8765，安装 GitHub 上的 DSH 插件，
检查 /health 返回成功，并告诉我还需要重启哪个程序。
不要删除现有索引、配置或项目数据。
```

AI 通常可以自动完成环境检查、安装插件、生成配置、启动转接层和健康检查。以下情况仍可能需要用户参与：

- DeepSeek Harness 只允许桌面界面管理 profile。
- `codebase-memory-mcp` 尚未安装，且其安装来源需要用户选择。
- AI 找不到本机 Codebase Memory 索引目录。
- DeepSeek Harness 需要用户手动重启或重新加载插件。

## 已提供的工具

- `cbm_projects` 列出索引项目
- `cbm_search` 搜索知识图谱符号
- `cbm_snippet` 读取符号源码
- `cbm_trace` 查询调用关系
- `cbm_arch` 获取架构摘要
- `cbm_search_code` 搜索索引源码文本

插件使用 Node.js 内置 `fetch`，不需要额外的运行时依赖。

## HTTP 转接层配置

转接层支持以下环境变量：

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `CBM_EXE` | `codebase-memory-mcp.exe` 或 `codebase-memory-mcp` | Codebase Memory MCP 可执行文件路径 |
| `CBM_HOST` | `127.0.0.1` | HTTP 监听地址 |
| `CBM_PORT` | `8765` | HTTP 监听端口 |

健康检查地址为 `http://127.0.0.1:8765/health`，MCP 地址为 `http://127.0.0.1:8765/mcp`。

## 开发验证

```powershell
npm test
npm run pack:check
```

## 许可证

MIT
