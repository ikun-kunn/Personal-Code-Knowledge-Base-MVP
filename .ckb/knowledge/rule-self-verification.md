---
kind: decision
status: active
title: Rule cases and explicit incident promotion preserve verification evidence
summary: Structural rule examples require compliant and violating cases with exact counts, and incident-derived drafts require fresh provenance, passing tests and human approval.
scope: ckb/**
anchors: ckb/rulecases.py:verify_rule_cases, ckb/ruleworkflow.py:rule_readiness, ckb/ruleworkflow.py:promote_rule
depends_on: .ckb/knowledge/executable-rule-cards.md, .ckb/knowledge/symbol-fingerprints.md
tests: tests/test_ruleworkflow.py, tests/test_contracts.py:ChangeContractTests.test_active_rule_suite_drift_is_governance_change_even_if_ignored
---

## Decision

The optional `cases` field references a bounded project-local JSON fixture
suite. Check source grammar and exact matcher counts, never execute snippets.
Configured suite failures make the real rule scan incomplete; CI uses strict
suite coverage for active executable rules. Fixture content is indexed for
freshness only, not search, and marked as rule-case evidence in the graph.

An incident-derived proposal is always draft. Readiness requires an active
direct incident with source anchors and declared regression tests, active
non-circular prerequisite cards, fresh indexed evidence, passing fixtures
and an actual source scan without findings. Declared tests do not imply that
the regression suite ran. Only an explicit human CLI approval changes status;
MCP has no promotion tool. Recheck readiness and evidence digests immediately
before writing, then refresh the index. This is a trusted local process.

## Verification

The rule workflow suite covers validation, exact counts, syntax failures,
stale evidence, draft isolation, preview findings and explicit approval.
The contract regression checks that changing a rule fixture triggers policy review.
