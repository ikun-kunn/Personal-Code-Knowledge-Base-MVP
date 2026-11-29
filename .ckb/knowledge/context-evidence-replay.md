---
kind: decision
status: active
title: Context evidence replay and labelled retrieval evaluation
summary: Opt-in receipts retain exact emitted context, source digests and evidence ranges; evaluate governed and search-only retrieval on a shared labelled source snapshot.
scope: ckb/**
anchors: ckb/contextpack.py:assemble_task_context, ckb/replay.py:capture_context, ckb/replay.py:verify_context, ckb/benchmark.py:benchmark_context
depends_on: .ckb/knowledge/verifiable-change-contracts.md
tests: tests/test_replay.py, tests/test_benchmark.py, tests/test_mcp.py
---

## Decision

Render citations and their offsets together; never recover provenance by parsing
the returned Markdown, which may include source text resembling a citation.
The ordinary task context, explicit replay capture and evaluation share the same
rendering; the latter two retain section offsets and full file SHA-256 evidence.
The impact preview uses the same read snapshot and records only shown chains.
Impact references are not retrieved source excerpts or guaranteed runtime calls.

Receipts are opt-in, local under `.ckb/context-receipts/`, and ignored by source
discovery and change-contract baselines. They store historical text, query and
source snippets; treat them as sensitive. The checksum detects accidental
modification, not adversarial forgery. Verification compares current regular
local file bytes and can separately regenerate the request to detect retrieval
drift. Missing and unavailable evidence cannot establish freshness. Replaying
and benchmarking do not count as actual task card citations.

## Evaluation

Versioned, hand-labelled task records declare required file and card paths.
Compare governed context (forced rules plus optional impact) against search-only
context with equal limits, character budgets and one index revision. Keep
content-source recall separate from source-reference recall, and report labelled
card recall, label precision, reciprocal rank and character utilization. Dataset
labels are incomplete; scores are not model-answer accuracy or token counts.
Exclude retrievable benchmark datasets to avoid label leakage. CI runs the
benchmark for visibility, with no unjustified numerical improvement gate.
