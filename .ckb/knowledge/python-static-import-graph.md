---
kind: decision
status: active
title: Python AST symbol and static import graph
summary: Index lexical definitions and explicit import references locally; report module ambiguity and candidate submodules without inventing runtime call edges.
scope: ckb/**
---

# Decision (2026-11-27)

Following the CodeGraph idea in TencentDB Agent Memory, extend the existing source-linked text index with Python AST definitions (classes, functions, methods, nested definitions), explicit import references, and lexical module identities. Store these as derived SQLite records and expose read-only symbol and direct incoming/outgoing dependency queries through the common core, CLI and MCP adapters. No source is imported or executed.

The file bytes are the parser input, including standard Python encoding declarations/BOM. AST syntax failures leave text retrieval available, remove stale structure and remain visible in index warnings until fixed. Source/config/parser version and the indexed `src/__init__.py` layout marker participate in refresh invalidation. Changing/deleting an importer replaces its own records; adding/deleting a target changes resolution at query time. Graph-only schema recovery retains the existing usable text index and invalidates the build fingerprint. An unexpected write failure rolls back both graph and text changes.

Module names come from indexed project paths (including conventional `src` layout when it is not an indexed package). An explicit import can resolve to a unique indexed lexical module only if its known ancestor packages are not ambiguous, non-package shadows, or incompatible physical roots. `from pkg import name` explicitly references `pkg`; a matching child module is a labelled `possible_submodule`, not a confirmed runtime target. Ambiguous and unindexed references are not assigned fabricated targets. Incoming dependencies only include edges with an actual indexed target; every result cites the import source line. Conditional or nested references are evidence of source syntax, not runtime reachability. No call graph, dynamic import resolution, arbitrary language inference or authorization guarantee is implied.

## Source and verification

- https://github.com/TencentCloud/TencentDB-Agent-Memory/blob/feat/server_team/MemoryKnowledge/README.md (independent Wiki and CodeGraph engines, source-index/storage boundaries).
- `ckb/structure.py`, `ckb/graph.py`, `ckb/indexer.py`, `ckb/storage.py`, `tests/test_graph.py`, `tests/test_mcp.py`.
