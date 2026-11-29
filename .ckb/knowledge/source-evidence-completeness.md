---
kind: incident
status: active
title: Evidence completeness must match actual indexed and parsed source
summary: Keep metadata-only rules, reject recovered parser trees, distinguish declaration entry and decorator spans, and preserve physical source line boundaries.
scope: ckb/**
anchors: ckb/sources.py:entries_for_source, ckb/retrieval.py:_assemble_adaptive, ckb/lint.py:_require_complete_tree, ckb/structure.py:_decorator_lines, ckb/symbolretrieval.py:symbol_coverage, ckb/model.py:physical_lines
tests: tests/test_compiler.py, tests/test_lint.py, tests/test_symbolretrieval.py
---

## Incident and resolution

The November 2026 review found four false evidence outcomes: legitimate
metadata-only pinned rules were omitted; a recovered syntax tree could pass
an executable check; a decorated Python definition could count as complete
without its decorator; and Unicode line separators could shift indexed text
relative to parser row numbers. All four violate evidence fidelity.

Preserve actual front matter as the cited body for empty-body cards, and
reserve room for omitted-pin warnings. A parse with errors is incomplete,
even when no rules match. Distinguish the AST entry line from the declaration
start; include decorators in full coverage and benchmark precision. Split
physical source lines according to parser newline conventions, preserving
Unicode separators embedded in source text. Schema version 4 and index
policy 12 rebuild derived ranges while preserving reviewed fingerprints.

Regression tests exercise real source citations and budget bounds, recovered
syntax trees including missing tokens, multiline decorators, legacy migration,
and Unicode separators under LF, CRLF and Python CR line endings.
