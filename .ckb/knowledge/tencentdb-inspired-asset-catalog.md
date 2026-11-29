---
kind: decision
status: active
title: TencentDB-inspired asset catalog governance
summary: Localize lifecycle/usage/fixed-binding asset dimensions as anchors, pinned rules, usage counters and doctor, fully offline.
scope: ckb/**
anchors: ckb/doctor.py:knowledge_health, ckb/storage.py:IndexStore.refresh_card_anchors
tests: tests/test_catalog.py
---

## Decision

Borrow TencentDB Agent Memory's asset-catalog dimensions (lifecycle, usage,
fixed binding, governance panel) but implement them with zero services and zero
new dependencies, reusing the existing SHA-256 incremental mechanism and the
derived SQLite index. The project files and Markdown cards stay the only source
of truth; the catalog is derived and rebuildable.

## What landed

- `anchors: path[:qualified_symbol], ...` optional front matter on any card.
  Refresh verifies each anchor: `missing_file`, `missing_symbol`, or `changed`.
  A `changed` anchor keeps its recorded digest and stays flagged until a human
  runs `ckb doctor --ack CARD`; it never auto-heals and never auto-downgrades
  card status. Warnings flow through the index report into `task_context`.
  Declared tests and card dependencies now share freshness checks, with
  ambiguous/unavailable symbols and transitive `dependency_stale` review hints.
  Versioned lexical symbol fingerprints and sticky review-pending state now
  refine file-digest checks without discarding previously reviewed baselines.
- `pinned: true` (rule cards only) leads the context pack and bypasses the
  ordinary rule cap, while total limit and budget still apply.
- `card_usage` counts task-level citations from `task_context` locally.
- `ckb doctor` / MCP `knowledge_health` report stale anchors, same-scope active
  rule overlap groups, status counts and usage. Read-only; review stays human.
- Schema v2 additive migration (`card_anchors`, `card_usage`, `entries.pinned`);
  WAL journal mode; bounded FTS candidate window (default 5000, rules exempt);
  FTS optimize on changing refreshes; explicit `index --vacuum`.

## Governance semantics (do not break)

- Stale is advisory, never an automatic status change — same philosophy as draft
  review. `acknowledge_card` clears recorded digests so the next refresh
  re-verifies against current source.
- Anchor targets are concrete paths (no globs); symbols are dotted identifiers
  matched against `python_symbols` / `foreign_symbols` qualified names.
- `delete_file` reconciles `card_usage`; `refresh_card_anchors` reconciles orphan
  and changed cards so a changed card's previous digests survive its own reindex.

## Deferred (honest scope)

Two-phase refresh, AST chunking, offline semantic recall, repo map, symbol
reference edges, executable ast-grep rule cards and exclude-glob remain future
work (ARCHITECTURE.md O2/O4/O5/O6/O7/O8). This round deliberately shipped the
catalog plus audit fixes A1/A2(WAL)/A3/A5/A10/A11 as one coherent, tested unit.

## Source or verification

tests/test_catalog.py (15 cases) + full suite 94/94; `ckb check` valid; real
index rebuilt to schema v2, WAL on, vacuum reclaimed ~25MB to ~2.6MB.
