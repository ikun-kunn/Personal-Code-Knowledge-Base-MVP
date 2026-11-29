---
kind: decision
status: active
title: Executable rule gates require a complete check
summary: A lint result passes only when all applicable checks complete without errors or findings; output limits never shorten the scan.
scope: ckb/**
anchors: ckb/lint.py:lint_rules, ckb/project.py:load_cards, ckb/sources.py:SourceIssue
depends_on: .ckb/knowledge/executable-rule-cards.md
tests: tests/test_lint.py, tests/test_mcp.py:McpTests.test_stdio_workflow
---

## Decision

The CLI and MCP share the same lint report. `complete` means there were no card,
pattern, discovery, read, parse or matcher errors. `passed` additionally requires
zero findings. Relevant files skipped by the size limit count as incomplete;
configured exclusions and ignored files remain outside the scan. `errors` retain
stage, source and applicable rule evidence, and `skipped_files` counts affected
source paths. CI runs both `ckb check` and `ckb lint` and requires a passing exit code.

The finding limit only caps returned evidence, not rule execution; count all
matches and report truncation so an unrelated later error cannot be hidden.
Share one matcher parse per applicable source and select TSX grammar for `.tsx` files.
Reject recovered error nodes or missing tokens, and validate Python syntax with
its native AST parser; zero matches in an incomplete tree are not a passing scan.
The cheap bracket check is deliberately best effort around language-specific
literals; matcher compilation provides the additional validation when available.

## Rationale and verification

O8 acceptance review identified incomplete scans appearing successful, TSX
grammar mismatch and escaped-literal false rejections. Regression tests in
`tests/test_lint.py` exercise actual matches, scope, errors, truncation and valid
literals; `tests/test_mcp.py` checks complete, violating and incomplete reports
over MCP stdio. The check is structural and does not claim semantic completeness.
