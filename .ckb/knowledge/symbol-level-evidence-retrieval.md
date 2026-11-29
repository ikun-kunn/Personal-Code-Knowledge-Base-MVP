---
kind: decision
status: active
title: Symbol-level retrieval measures actual declaration coverage
summary: Resolve qualified lexical definitions, prioritize distinct requested symbols and measure actual visible source ranges with symbol-aware benchmark labels.
scope: ckb/**
anchors: ckb/symbolretrieval.py:plan_symbols, ckb/symbolretrieval.py:plan_suggestions, ckb/symbolretrieval.py:visible_source_lines, ckb/symbolretrieval.py:symbol_coverage, ckb/benchmark.py:_symbol_metrics
depends_on: .ckb/knowledge/adaptive-context-compiler.md
tests: tests/test_symbolretrieval.py
---

## Decision

Treat exact qualified lexical names as structural evidence, not runtime
resolution. Prefer declarations within the explicitly requested file while
reporting ambiguity and bounded matches. Do not fall back from a missing
qualified name to another owner's leaf method. Distinguish explicit identifier
requests from ordinary words and lexical suggestions. Suggestions use bounded
identifier-component and declaration-nearby text alignment plus declared anchors.

Reconstruct contiguous declaration ranges from mutually consistent indexed
chunks, without reading live files during the snapshot. Multiple requested
declarations in one file may receive separate slots. Keep applicable rules,
pinned priority, file diversity, exact citations and hard character budgets.
Do not repeat overlapping source lines. Preserve the prior adaptive policy as
a baseline; symbolic is the default context strategy.

## Evidence and evaluation

Compute symbol coverage from actual exposed body offsets and equality to
indexed lines. A clipped line, a heading, a candidate name or an impact chain
does not establish full line coverage. Entry-line visibility is not a full
signature; complete coverage refers to the indexed declaration span. Python's
`start_line` remains the AST definition entry; `declaration_start_line` includes
the first decorator introducer, including multiline expressions. A migrated
but not yet rebuilt index has an unknown declaration span and cannot certify
complete coverage. Report absence,
partial lines, body-only visibility and full coverage separately. Keep receipts
immutable and preserve historical strategies. Version 2 benchmark tasks declare
path and qualified-name labels, optionally a start line for ambiguous definitions.
Compare all four strategies under identical snapshots and budgets; path and symbol
labels are incomplete relevance judgments, not proof of model correctness.
