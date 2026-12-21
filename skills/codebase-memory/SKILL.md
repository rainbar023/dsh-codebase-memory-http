---
name: codebase-memory
description: Use Codebase Memory for symbol discovery, source snippets, call graph tracing, and architecture questions.
whenToUse: Use when exploring code structure, tracing callers and callees, finding definitions, or assessing refactoring impact.
---

## Codebase Memory

Use the indexed knowledge graph for structural questions about a repository.

1. Call `cbm_projects` to identify the indexed project.
2. Use `cbm_search` to find functions, classes, interfaces, and files.
3. Use `cbm_trace` to inspect inbound and outbound call paths.
4. Use `cbm_snippet` to read a specific symbol.
5. Use `cbm_arch` for component relationships and `cbm_search_code` for indexed text search.

Use regular file reading for exact string searches, configuration files, and non-code assets.
