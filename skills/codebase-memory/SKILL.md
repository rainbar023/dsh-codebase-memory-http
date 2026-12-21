---
name: codebase-memory
description: 使用 Codebase Memory 定位符号、读取索引片段、查询调用关系和架构。
whenToUse: 探索代码结构、查找定义、分析调用方与被调用方、评估修改影响面时使用。
---

## 使用流程

1. 使用 `cbm_projects` 确认索引项目。
2. 使用 `cbm_search` 定位函数、类、接口或文件。
3. 使用 `cbm_trace` 查询调用路径，并结合源码引用搜索核实影响面。
4. 使用 `cbm_snippet` 获取符号片段，查看结果中的来源和验证元数据。
5. 使用 `cbm_arch` 查看组件关系，使用 `cbm_search_code` 搜索索引文本。

## 证据边界

- `source_mode: outline` 表示结构概要。`content_verified: false` 表示片段未验证，`store_generation: legacy` 表示旧存储来源。这些结果可用于定位签名、成员和行号，逐行分析实现时必须使用文件 `read` 读取当前源码。
- 调用图可能漏掉边。`callers_total: 0` 只表示索引未发现调用方，不能据此判断无人调用或可以安全删除。
- 评估影响面时，先查询调用图，再用源码引用搜索和文件 `read` 验证，明确记录覆盖范围与未确认部分。
- 索引文本也可能落后于当前工作区。精确字符串、配置、非代码文件和最终实现结论以当前文件为准。

HTTP 转接层只传输上游返回的数据，不补齐源码或调用关系。不要因为 HTTP 请求成功而推断索引完整。
