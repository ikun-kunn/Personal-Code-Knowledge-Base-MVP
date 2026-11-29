---
kind: decision
status: active
title: Versioned symbol fingerprints refine freshness without auto-approval
summary: Compare unique lexical declarations with an explicit fingerprint basis, preserve file fallback and reviewed baselines across schema migration and unresolved targets.
scope: ckb/**
anchors: ckb/structure.py:_StructureVisitor._definition, ckb/structure.py:declaration_fingerprint, ckb/storage.py:IndexStore.refresh_card_anchors
depends_on: .ckb/knowledge/knowledge-evidence-graph.md
tests: tests/test_fingerprints.py, tests/test_contracts.py:ChangeContractTests.test_contract_ignores_unrelated_symbol_edits_for_freshness
---

## Decision

Python declarations hash AST fields without locations. JS/TS and Java hash
actual declaration byte spans with relevant declaration wrappers; Vue script
symbols include the script opening tag. Whole-file anchors and unsupported
declaration fingerprints (e.g. the Vue component navigation marker) retain
file hashes. Each mode is versioned and exposed with the source-linked symbol.
These are lexical comparisons, not guarantees about ambient dependencies,
runtime behaviour or semantic equivalence.

Persist both reviewed and observed hashes/bases. Schema v3 migration only
converts a verified legacy file anchor to a symbol baseline if the reviewed
file digest still matches and no direct drift is pending. Missing, ambiguous
or unavailable evidence never overwrites previously reviewed evidence.
Direct drift stays pending through restores and temporary loss of evidence;
explicit acknowledgement clears the baseline, with `pending_refresh` until
the next successful re-verification. Derived dependency hints are recomputed.

## Verification

`tests/test_fingerprints.py` covers unrelated edits, location shifts, Python
AST changes, declaration modifiers, Vue fallback, migration, restoration and
transitive review. The contract regression verifies unrelated sibling edits
do not force a needless review of a symbol-anchored card.
