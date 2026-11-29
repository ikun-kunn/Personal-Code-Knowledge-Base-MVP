---
kind: rule
status: active
title: Inner layers must not import the CLI
summary: Enforce the layering invariant that core/index/storage never depend on cli
scope: ckb/[a-z]*.py
language: python
severity: error
pattern: from .cli import $$$N
cases: .ckb/rule-cases/no-cli-import-in-layers.json
depends_on: .ckb/knowledge/executable-rule-cards.md
---

The CLI is the outermost adapter. Inner layers (model, project, sources, indexer,
storage, retrieval, core, doctor, lint) must not import `ckb.cli`; dependencies
point inward only. This executable rule card makes that architectural invariant
mechanically checkable via `ckb lint` and MCP `check_rules`.

The declared case suite verifies allowed and prohibited imports and exact
match counts before this rule participates in the real repository check.

The scope glob `ckb/[a-z]*.py` deliberately skips the underscore-prefixed entry
point `__main__.py`, which is itself an outer adapter and may import the CLI.
