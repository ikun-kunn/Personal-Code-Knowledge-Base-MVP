---
kind: decision
status: active
title: Knowledge evidence graph preserves declarations and uncertainty
summary: Connect cards, lexical source symbols, rule checks and declared tests; traverse reverse evidence dependencies and propagate review hints without inventing coverage.
scope: ckb/**
anchors: ckb/evidence.py:knowledge_evidence, ckb/storage.py:IndexStore.replace_card_evidence, ckb/project.py:card_evidence_specs
depends_on: .ckb/knowledge/tencentdb-inspired-asset-catalog.md
tests: tests/test_evidence.py, tests/test_contracts.py:ChangeContractTests.test_contract_carries_transitive_knowledge_and_declared_tests
---

## Decision

Persist exact declarations (`anchors`, `depends_on`, `tests`, `pattern`) in a
derived evidence table alongside sources and structure, in the same refresh
transaction. Reverse declared card dependencies connect a source change to
knowledge that relies on it. Scope matches are applicability hints, not edges.
Every explicit edge cites the original front-matter line. Duplicate lexical
definitions are ambiguous, and unavailable grammar data is not missing proof.

Declared tests are not executed tests. Static import chains and test filenames
only identify candidates. Keep these evidence types distinct, including in
change contracts and truncated graph results. An active card's inactive or
missing prerequisite requires review. Upstream stale evidence yields dependent
review hints without automatically changing card status.

## Verification and boundary

`tests/test_evidence.py` checks source-linked relationships, cycles, dangling
and ambiguous references, transitive freshness, schema recovery and bounds.
Contracts consume the untruncated active relationship closure. The graph is
local and static; unique source symbols use versioned fingerprints where
available, and file digests remain the conservative fallback. See
`symbol-fingerprints.md`.
