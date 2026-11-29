---
kind: decision
status: active
title: Bound reverse dependency impact with evidence chains
summary: Traverse static Python imports in one saved index snapshot; prefer indexed chains and propagate candidate uncertainty without claiming runtime impact.
scope: ckb/**
---

# Decision (2026-11-27)

Use the common `graph.DependencyView` resolver in `impact.py` so direct dependency and change-impact queries interpret module identities and conflicts identically. Build a reverse adjacency map once inside one SQLite read snapshot. Breadth-first traversal follows importers for at most eight hops, excludes the original target and deduplicates reached files even when source imports cycle. Apply the result limit after traversal and report depth and result limits separately.

Run exact indexed-module traversal and, when enabled, a traversal including labelled `possible_submodule`, `possible_module` or `possible_component_use` edges. Prefer an indexed chain over a candidate chain within the requested depth, even when the candidate is shorter. Report `minimum_depth` as the shortest path in the selected graph and `depth` as the chosen evidence chain length. A `possible_chain` has at least one candidate hop; every hop retains its original source path, line, module and resolution. Ambiguous or unindexed references never become invented edges. Coverage counts include all indexed structure files, Python files, parse errors, unavailable parser files and unresolved reference records across the project.

An optional exact lexical symbol name returns its indexed definition locations and prioritizes direct `from ... import name` evidence at the final hop (`named_import` or `enclosing_name_import`). This never proves that a transitive importer calls that symbol. Other importers remain file-level review candidates. An invalid target AST can still have incoming module references but cannot provide symbol definitions. Dynamic imports, function-call graphs and complete runtime effects are not inferred.

After `task_context` refresh, an existing indexed supported-language target with a sufficient context budget gets a short static impact preview (up to two hops and five results, no more than 20 percent of remaining characters and 900 characters overall). Keep rule/source retrieval dominant; skip missing/new targets and glob scopes, permit callers to disable it, and do not truncate a path/line citation. The preview suggests files to inspect; it does not authorize editing those files or certify a refactor safe.

## Source and verification

- `ckb/graph.py`, `ckb/impact.py`, `ckb/core.py`, `ckb/cli.py`, `ckb/mcp_server.py`.
- `tests/test_impact.py` tests cycles, exact versus candidate paths, symbol evidence, depth and count limits, source deletion, parse failures, and preview budget. `tests/test_mcp.py` tests the actual stdio integration.
