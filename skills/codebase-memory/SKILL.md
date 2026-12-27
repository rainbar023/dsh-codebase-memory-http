---
name: codebase-memory
description: 使用 Codebase Memory 定位符号、读取索引片段、查询调用关系和架构。
whenToUse: 探索代码结构、查找定义、分析调用方与被调用方、评估修改影响面时使用。
---

## 使用流程

1. 使用 `cbm_projects` 确认索引项目。
2. 使用 `cbm_status` 查看索引时间、监听状态和文档链接，并与当前 Git HEAD 核对。不要仅凭 ready 判断索引已同步。
3. 使用 `cbm_search` 定位函数、类、接口或文件。
4. 使用 `cbm_trace` 查询调用路径，并结合源码引用搜索核实影响面。
5. 使用 `cbm_snippet` 获取符号片段，读取实现时指定 `source_mode: full`，并查看来源和验证元数据。
6. 使用 `cbm_arch` 查看组件关系，可通过 `directory` 和 `aspects` 限定范围。使用 `cbm_search_code` 搜索索引文本，正则查询必须设置 `regex: true`。
7. 除项目列表外，每次调用必须指定 `project`。

## 证据边界

- `source_mode: outline` 表示结构概要。`content_verified: false` 表示片段未验证，`store_generation: legacy` 表示旧存储来源。这些结果可用于定位签名、成员和行号，逐行分析实现时必须使用文件 `read` 读取当前源码。
- 调用图可能漏掉边。`callers_total: 0` 只表示索引未发现调用方，不能据此判断无人调用或可以安全删除。
- 评估影响面时，先查询调用图，再用源码引用搜索和文件 `read` 验证，明确记录覆盖范围与未确认部分。
- 索引文本也可能落后于当前工作区。精确字符串、配置、非代码文件和最终实现结论以当前文件为准。

HTTP 转接层只传输上游返回的数据，不补齐源码或调用关系。不要因为 HTTP 请求成功而推断索引完整。

## 索引维护边界

- 查询已有项目不会自动注册该项目的文件监听。`watch.watched: false` 和 `reason: not_session_project` 表示这个项目没有作为任何活跃 MCP 会话的工作目录，不能据此认定全局 auto_watch 已关闭。
- 上游在 auto_watch 启用时，可通过活跃会话内成功执行 `index_repository` 注册项目；一条会话只覆盖一个工作目录，目录联接不会连带指向的仓库。多仓库自动更新使用 `bridge/cbm_watch_holder.py`（Windows 安装脚本的 `-WatchProjects` 会注册对应登录任务）。插件升级后，已安装目录中的 `bridge/update-windows-task.ps1` 会按现有任务配置改用新版的转接和监听脚本并重启任务。监听是否生效必须重新检查状态，并保留对应的活跃会话。
- `doc_links` 提示旧索引时，需要刷新索引才能建立对应功能，不能靠 HTTP 重连修复。
- `cross_repo.status: never_run` 表示未运行跨仓库分析。它不是 HTTP 连接故障，也不保证运行后能够识别数据库驱动的动态路由。
- Route 节点来自静态抽取，可能包含示例、外部地址或误识别。路由总数不能作为真实菜单、已部署接口或完整运行时路由的结论。
- 用户只要求读取项目信息时，报告索引过期及证据边界，保留工作区修改。不要自动重建索引、执行跨仓库分析或操作数据库。
- 遇到 HTTP 错误时保留请求阶段、状态码和错误详情。501 原因需要结合服务日志核实，不能通过反复重试或重建索引掩盖。
