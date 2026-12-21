# DSH Codebase Memory HTTP 插件与转接层

此仓库包含两部分：

- DeepSeek Harness 插件，将七个 `cbm_*` 工具连接到 Codebase Memory MCP 的 Streamable HTTP 服务。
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

先获取仓库，后续命令均在仓库目录执行。

```powershell
git clone https://github.com/rainbar023/dsh-codebase-memory-http.git
Set-Location dsh-codebase-memory-http
```

前台启动适用于排查问题。Windows 如需无窗口运行及登录启动，使用下文的计划任务安装脚本，无需同时运行前台命令。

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
Windows 请使用仓库提供的 install-windows-task.ps1 配置无窗口登录启动，
安装后验证 cbm_projects 可调用，不能仅以 /health 成功作为安装成功的依据。
不要删除现有索引、配置或项目数据。
```

AI 通常可以自动完成环境检查、安装插件、生成配置、启动转接层和健康检查。以下情况仍可能需要用户参与：

- DeepSeek Harness 只允许桌面界面管理 profile。
- `codebase-memory-mcp` 尚未安装，且其安装来源需要用户选择。
- AI 找不到本机 Codebase Memory 索引目录。
- DeepSeek Harness 需要用户手动重启或重新加载插件。

## Windows 无窗口运行与登录启动

在仓库目录执行以下命令，`-Executable` 必须替换为本机 MCP 程序的实际路径。脚本使用 Python 自带的 `pythonw.exe`，无需额外依赖。

```powershell
.\bridge\install-windows-task.ps1 -Executable 'C:\实际安装目录\codebase-memory-mcp.exe' -WorkingDirectory 'E:\实际工作区'
```

`WorkingDirectory` 指定 MCP 子进程的工作区，默认是此仓库根目录。请使用存在的普通工作区目录。程序安装目录被上游视为受限路径，从该目录启动会导致监听注册后又被撤销。不要将用户主目录、凭据目录或系统目录用作工作区。

脚本会创建或更新当前用户的 `Codebase Memory MCP HTTP Bridge` 登录计划任务。更新已有任务时会短暂重启这个转接服务，使旧的 HTTP 会话失效。DSH 若仍持有旧会话，需要重新加载插件。不要移动注册任务时使用的仓库目录。

转接层及其启动的 MCP 子进程均使用无窗口方式运行。日志默认保存在 `%LOCALAPPDATA%\codebase-memory-mcp\http-bridge.log`，每份最大 2 MiB，保留三份历史文件。客户端正常断连仅记录 INFO，程序和上游服务异常保留错误堆栈。

`/health` 只验证 HTTP 服务可用。安装后还应让 DSH 调用 `cbm_projects`，并对已有项目执行一次符号搜索，以确认上游连接和索引可用。

## 索引与调用图的使用限制

- 当片段包含 `source_mode: outline`、`content_verified: false` 或 `store_generation: legacy` 时，应把它作为结构和行号线索。分析逐行实现需要使用文件 `read` 核实当前源码。
- 调用图可能不完整。`callers_total: 0` 只表示索引中没有找到调用方，不能作为无人调用、删除安全或完整影响面的结论。请结合源码引用搜索和文件 `read` 交叉验证。
- HTTP 转接层不会补齐索引内容或调用关系，这些限制来自上游索引。升级插件或转接层不会自动修复旧索引。

## 索引新鲜度与连接故障

分析已有项目时，先调用 `cbm_projects` 获取项目名，再调用 `cbm_status`。`ready` 表示索引可以查询，不代表它与当前工作区一致。索引时间明显早于当前提交时，相关结论需要读取当前源码验证。

`watch.watched: false` 且 `reason: not_session_project` 表示当前会话尚未注册该项目，查询操作本身不会注册监听。在全局 auto_watch 已启用时，可在活跃 MCP 会话中成功执行 `index_repository` 注册项目，然后复查状态。插件的只读工具不会为了查询自动重建索引。

旧索引的 `doc_links` 错误需要刷新索引处理。`cross_repo.status: never_run` 表示尚未执行跨仓库分析。这两项与 HTTP 是否连通是不同状态。跨仓库分析也不能替代数据库或运行时验证。

Route 节点可能包含示例路径、外部 URL 或误识别，不能把节点数量当作真实菜单或完整路由清单。

HTTP 请求出错时，新版客户端会报告请求阶段、状态码和最多 500 字符的响应详情。转接层会记录 HTTP 错误的请求方法、路径、状态和传输长度，不记录查询参数或请求正文。501 的原因需要结合这些日志定位，不能用索引重建代替连接排查。

上游 0.13.0 有一项需要特别注意的行为。即使 `index_repository` 设置 `persistence: false`，只要项目已经存在 `.codebase-memory` 导出文件，上游在发布索引后仍会更新这些文件。该参数不能保证已有 `artifact.json` 和 `graph.db.zst` 保持原样。维护前需要备份原始文件，并核对哈希。

## 已提供的工具

- `cbm_projects` 列出索引项目
- `cbm_status` 只读检查索引时间、覆盖诊断、文档链接和监听状态
- `cbm_search` 搜索知识图谱符号
- `cbm_snippet` 读取符号源码，可用 `source_mode: full` 获取实现，单次最多 500 行
- `cbm_trace` 查询调用关系
- `cbm_arch` 获取架构摘要，可用 `directory` 限定目录，`aspects` 指定 `overview`、`file_tree`、`routes` 等分析内容
- `cbm_search_code` 搜索索引源码文本，默认按字面量匹配，`regex: true` 启用正则，`file_pattern` 使用 glob

除 `cbm_projects` 外，其余工具都必须明确指定 `project`。`cbm_arch` 不提供深度参数，上游架构接口不支持该参数。

插件使用 Node.js 内置 `fetch`，不需要额外的运行时依赖。

## HTTP 转接层配置

转接层支持以下环境变量：

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `CBM_EXE` | `codebase-memory-mcp.exe` 或 `codebase-memory-mcp` | Codebase Memory MCP 可执行文件路径 |
| `CBM_HOST` | `127.0.0.1` | HTTP 监听地址 |
| `CBM_PORT` | `8765` | HTTP 监听端口 |
| `CBM_WORKING_DIRECTORY` | 继承转接层的工作目录 | MCP 子进程工作区，也可用 `--working-directory` 指定 |
| `CBM_LOG_FILE` | 本机状态目录中的 `http-bridge.log` | 日志文件路径 |

健康检查地址为 `http://127.0.0.1:8765/health`，MCP 地址为 `http://127.0.0.1:8765/mcp`。

## 开发验证

```powershell
npm test
npm run pack:check
python -m unittest discover -s test -p 'test_*.py'
```

## 许可证

MIT
