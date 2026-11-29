---
kind: decision
status: active
title: Optional multi-language grammar adapters and conservative dependency resolution
summary: Keep Python AST and local text retrieval dependency-free; add optional Tree-sitter JavaScript, TypeScript and Java structure records and share graph and impact APIs.
scope: ckb/**
---

# Decision (2026-11-27)

Use official Tree-sitter Python bindings and JavaScript (including JSX), TypeScript/TSX, and Java grammars as the optional `languages` extra. The base package continues to use Python's standard AST and local SQLite/FTS5 without third-party parsers. `language_structure.py` registers actual grammar availability and versions; language adapters extract only syntax-supported named declarations and explicit import/re-export references from UTF-8 source, without executing code. The Python and foreign structure groups share source-file replacement and deletion transactions in the same derived SQLite index. Parser version/availability changes invalidate the build fingerprint. Missing optional grammars leave source text searchable and aggregate warnings per language; syntax failure removes stale structure and records a persistent warning. Foreign-only schema recovery preserves usable Python and text rows.

Use the same `find_symbols`, `find_dependencies`, `analyze_impact` and bounded task context preview for all indexed languages, with an additive `language` field and a symbol query language filter. ECMAScript relative path imports resolve an exact indexed JS/TS file as `indexed_module`; unique inferred extension/index-file candidates are explicitly `possible_module`, with multiple candidates unresolved. Preserve explicit TypeScript type-only imports and re-exports as distinct `import_type_*` / `export_type_*` kinds, retaining their static graph evidence without treating them as value bindings. Bare packages, aliases, dynamic imports, CommonJS require, transformed or escaped specifiers and resolver-specific precedence are not guessed. Java resolves explicit type/static-owner imports by declared package and lexical type names, marking duplicate declarations ambiguous; package wildcards and same-package implicit imports do not fabricate edges. Java and ECMAScript never create edges to one another based on coincident symbol names. These are source relationships, not compilation success or runtime calls.

`possible_module`, `possible_submodule` and `possible_component_use` propagate uncertainty across impact chains and are excluded by `--indexed-only`. Report indexed source totals, Python totals, syntax errors, missing-parser files and unresolved references. Preserve the earlier API and actual source citations; language, coverage and index counts are additive. Vue SFCs use the same adapters and graph with an optional HTML grammar; see the `vue-sfc-structure` decision. For full local use install `.[mcp,languages]` in a dedicated project environment and run the CLI/MCP with that interpreter.

## Source and verification

- https://github.com/tree-sitter/py-tree-sitter — official parser binding API.
- https://github.com/tree-sitter/tree-sitter-javascript, https://github.com/tree-sitter/tree-sitter-typescript, https://github.com/tree-sitter/tree-sitter-java — official grammars.
- `ckb/language_structure.py`, `ckb/lang_ecmascript.py`, `ckb/lang_java.py`, `ckb/language_graph.py`, `ckb/graph.py`, `ckb/storage.py`, `ckb/indexer.py`, `ckb/impact.py`, `tests/test_multilang.py`, `tests/test_mcp.py`.
