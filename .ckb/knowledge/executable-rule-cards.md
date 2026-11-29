---
kind: decision
status: active
title: Executable rule cards turn knowledge into constraints
summary: Optional ast-grep patterns on active rule cards are executed by ckb lint and MCP check_rules with dual evidence
scope: ckb/**
anchors: ckb/lint.py:lint_rules, ckb/project.py:parse_card
tests: tests/test_lint.py
---

## Decision

A rule card may carry optional `language`, `pattern` and `severity` front matter.
When the `[lint]` extra (ast-grep-py) is installed, `ckb lint` and the MCP
`check_rules` tool execute every active rule card that has a pattern over the
source files matching its scope. Each finding cites two locations: the rule card
(`rule_path:rule_line`) and the offending code (`path:start_line-end_line`), so a
violation is always traceable to both the constraint and the evidence.

## Why this is the differentiator

Most retrieval tools inject rules as prompt text and hope the model complies.
ckb makes a rule mechanically checkable: the same Markdown card that informs the
agent also gates CI (`ckb lint` exits non-zero on findings or incomplete checks). Knowledge and
enforcement share one source of truth, closing the loop the asset catalog opened.

## Guardrails

- Only active rule cards run; draft and deprecated cards stay inert.
- Languages are limited to python/javascript/typescript/java; Vue is excluded
  because ast-grep has no Vue grammar and would panic natively.
- Patterns are single-line and receive a best-effort literal/comment-aware
  bracket pre-check; `ckb check` compiles matchers when the extra is present.
- TypeScript rules select the TSX grammar for `.tsx` files; JavaScript covers JSX.
- A passing report requires `complete` and zero findings; report source and
  matcher errors instead of silently skipping them. The findings limit caps
  output only, not the scan. See `executable-check-completeness.md`.
- Configured positive/negative case suites must pass before their rule scans
  can report success. CI requires suites for all executable active rules.
  See `rule-self-verification.md` for the human-reviewed promotion workflow.
- Without the extra, `ckb lint` returns install guidance instead of crashing, and
  cards without patterns remain ordinary knowledge cards.

## Boundary

Single-line structural patterns only; no cross-file or semantic analysis. This is
a constraint check, not a replacement for a full linter or type checker.
