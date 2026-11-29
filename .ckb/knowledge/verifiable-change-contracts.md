---
kind: decision
status: active
title: Verifiable change contracts bind tasks to observed evidence
summary: Snapshot the actual Git working tree before edits and verify scoped changes, governed knowledge, structural rules and explicitly selected test evidence afterward.
scope: ckb/**
anchors: ckb/contracts.py:begin_contract, ckb/contracts.py:verify_contract
depends_on: .ckb/knowledge/executable-check-completeness.md, .ckb/knowledge/tencentdb-inspired-asset-catalog.md
tests: tests/test_contracts.py, tests/test_mcp.py:McpTests.test_change_contract_workflow
---

## Decision

Change contracts connect task context, static impact, knowledge freshness and
executable rule checks. The baseline records working-tree content digests,
including existing dirty changes, not just Git HEAD. Store the baseline and
independent verification receipts under ignored `.ckb/contracts/`. Report
actual additions, deletions and modifications against declared scopes. Rule
or governance configuration changes and relevant stale knowledge require
review; missing verification evidence never becomes a passing result.
The evidence graph supplies the complete active dependency closure and declared
test references, separately from static test candidates and actual test runs.

An optional fixed `python-unittest` test profile needs an explicit run request.
Report missing or empty evidence separately from success. No arbitrary command
from a card is executed. Impact chains and suggested tests are advisory.

## Boundary and verification

The snapshot covers tracked and unignored regular working files plus project
metadata, excludes derived receipts/index files, and checks before/after
stability. This is not a sandbox, signed attestation, or proof of semantic
correctness. Changes to rules are not automatically approved.

The core API is shared by CLI and optionally enabled MCP tools. Regression
coverage: `tests/test_contracts.py` and MCP stdio workflow in `tests/test_mcp.py`.
