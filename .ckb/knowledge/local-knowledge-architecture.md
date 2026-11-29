---
kind: decision
status: active
title: Local knowledge modules and derived index lifecycle
summary: Separate editable knowledge assets, source discovery, transactional derived index, scoped retrieval and client adapters while preserving the core API.
scope: ckb/**
---

# Decision (2026-11-27)

Inspired by the separation of engines, storage, source fetching and integrations in TencentDB Agent Memory's Knowledge Service, keep the Personal Code Knowledge Base a local modular single-process application. The CKB CLI and MCP server depend on the same `ckb.core` facade, not each other's implementation. `mcp_bridge` remains an opt-in integration adapter.

Project source and `.ckb/knowledge/*.md` are authoritative. The SQLite index is derived and can be reconstructed. The build fingerprint includes the indexing policy and configuration; an outdated index is refreshed atomically. Missing derived-data tables invalidate incomplete index state; migration and refresh serialize through SQLite write transactions. File hashes support incremental updates when the build fingerprint matches. Invalid cards are isolated and stale card entries removed; refresh reports warnings while strict `check` rejects malformed assets. Unexpected storage failures roll back the refresh and fingerprint together.

Search ranks only eligible candidates, retaining a bounded top-k after filtering instead of capping the unfiltered candidates. A scoped task applies matching active cards; a task without a target uses only global cards. Ordinary source and documentation stay searchable rather than acting as governance rules. The context budget applies to the complete pack, and truncated excerpts cite the actual shown source lines. Drafts are never promoted automatically.

Do not introduce a proxy, remote embeddings, a graph database, background workers or multi-user authentication without a proven use case. The current `scope` is a relevance/convention boundary within one trusted local project, not an authorization system. Python AST and optional JavaScript/TypeScript/Java/Vue parser adapters supply source evidence, `graph.py` queries it, and `storage.py` persists text and structure atomically. `impact.py` reuses the same dependency view to trace bounded reverse evidence chains. Code dependencies and graph edges must have explicit source evidence and cannot be inferred from plain text matches alone. See the `python-static-import-graph`, `multi-language-structure`, `vue-sfc-structure`, and `static-impact-analysis` decisions for their resolution and traversal limits.

## References and verification

- https://github.com/TencentCloud/TencentDB-Agent-Memory#technical-implementation — governed assets and demand-driven retrieval, distinct from full-context injection.
- https://github.com/TencentCloud/TencentDB-Agent-Memory/blob/feat/server_team/MemoryKnowledge/README.md — knowledge engines, source fetching, storage and integration separation.
- Local contracts: `ckb/core.py`, `ckb/model.py`, `ckb/project.py`, `ckb/sources.py`, `ckb/storage.py`, `ckb/indexer.py`, `ckb/retrieval.py`, `ckb/cli.py`, `ckb/mcp_server.py`, and `tests/test_core.py`.
