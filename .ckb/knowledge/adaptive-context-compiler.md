---
kind: decision
status: active
title: Adaptive context compilation preserves target and evidence diversity
summary: Prioritize explicit target paths, lexical definitions and applicable knowledge anchors in a bounded, non-overlapping context pack while retaining prior policies for comparison.
scope: ckb/**
anchors: ckb/compiler.py:plan_candidates, ckb/retrieval.py:_assemble_adaptive, ckb/retrieval.py:_unseen
depends_on: .ckb/knowledge/context-evidence-replay.md
tests: tests/test_compiler.py
---

## Decision

Ordinary lexical search remains unchanged. Adaptive task compilation uses a
bounded lexical candidate window and independent indexed target and exact-name
symbol seeds. Applicable active cards with matching text or declared anchors can
nominate additional source paths. Exact indexed imports supply advisory local
source candidates. None of these signals assert runtime behavior.

Keep pinned rules first within the hard character and section limits. Reserve
capacity for distinct target/code/knowledge paths, prefer the best chunk per
path, divide remaining characters by role and remove previously emitted line
ranges before excerpts are rendered. The exact citation, source digest and text
offsets must describe the actual emitted excerpt; a nomination reason alone is
not proof that the complete symbol was displayed. Label stale selected cards
for review without acknowledging them. Metadata-only cards cite their actual
front matter rather than being dropped. Omitted pinned rules are explicit in
structured output, with a bounded notice in plain-text context as well.

## Evaluation and compatibility

Retain governed and search-only baselines and benchmark them with adaptive
compilation against the same labelled dataset, source snapshot and budget.
Measure target content hits and repeated source-line coverage alongside I13
metrics. Do not train or tune lookup tables on dataset labels. Stored receipts
remain immutable; regeneration reports strategy drift separately from file
changes. The CLI can inspect compiler reasons without writing a receipt.
