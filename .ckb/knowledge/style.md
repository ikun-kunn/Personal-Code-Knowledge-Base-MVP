---
kind: rule
status: active
title: Knowledge base coding conventions
summary: Python naming, CLI and core boundaries, errors, tests, and output contracts.
scope: **
---

## Naming
Use snake_case for modules, functions, and variables; PascalCase for data classes. Name public commands after user actions.

## Layers
Keep `ckb/core.py` as the stable application facade for CLI and MCP. Put configuration and durable knowledge cards in `project.py`, source discovery/chunking in `sources.py`, Python AST extraction and shared structure values in `structure.py`, optional parser registration in `language_structure.py`, grammar-specific extraction in `lang_ecmascript.py`/`lang_java.py`/`lang_vue.py`, SQLite persistence in `storage.py`, refresh orchestration in `indexer.py`, ranking/context formatting in `retrieval.py`, static symbol/dependency queries in `graph.py` with foreign resolver rules in `language_graph.py`, and bounded reverse impact traversal in `impact.py`. Shared knowledge value types and scope rules belong in `model.py`. Dependencies point inward; domain/index/retrieval code must not import CLI or MCP, print, or depend on command-line arguments.

## Errors
Raise `ValueError` for invalid user input and malformed cards. Catch expected input and I/O errors at the CLI boundary and print one actionable error. Avoid silently accepting malformed metadata.

## Tests
Test indexing, updates, deletion, Chinese retrieval, scope filtering, and context limits with temporary directories. Run `python -m unittest discover -s tests -v` before delivery.

## APIs
Public core functions accept a project `Path` and return data. `search` returns source-linked `Entry` values; `context` returns bounded Markdown. CLI `--json` emits valid UTF-8 JSON without extra progress text.
