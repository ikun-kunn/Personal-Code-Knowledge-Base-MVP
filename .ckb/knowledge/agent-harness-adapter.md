---
kind: decision
status: active
title: Agent harness adapters coordinate opt-in local task governance
summary: Bind a single live coding task to a stable change contract and persisted lifecycle, translate native host events and retain portable MCP entry points.
scope: ckb/**
anchors: ckb/harness.py:start_task, ckb/harness.py:pre_write, ckb/harness.py:resume_task, ckb/harness.py:finish_task, ckb/harness_adapters.py:handle_hook
depends_on: .ckb/knowledge/verifiable-change-contracts.md, .ckb/knowledge/context-evidence-replay.md
tests: tests/test_harness.py
---

## Decision

Keep durable task state in a separate ignored SQLite store, not the rebuildable
source index. One live task per trusted Git worktree reserves its immutable
contract before edits. Pause/resume preserves the original baseline and may
prepare fresh context; cancel does not revert user changes. Optimistic revision
checks prevent an interrupted verification from certifying a superseded task.

Pre-write checks accept only explicit local file paths and enforce declared
scopes and observable Git coverage. Native adapters translate recognized file
tools, never parse or execute arbitrary shell commands. Record post-tool
observation separately from successful execution or actual source changes.
Stable call IDs permit pairing and idempotency; missing IDs are labelled rather
than fabricated. Outstanding paired writes must be recovered explicitly before
verification. Completion requires a passing change-contract report, not a host
Stop event; no automatic retry or approval override.

## Integration and verification

Explicit @ckb directives opt into the native Codex, Claude Code, Cursor and
Gemini CLI adapters. Ordinary prompts and transcript/tool output are not stored.
MCP tools require --allow-harness and can be called cooperatively by other local
hosts. Generates config fragments only; host trust, approval and sandbox remain
authoritative. The adapter is not a complete security boundary or an agent
runner. Verification uses the actual observed worktree and only an explicitly
selected test profile. Host protocol fixture tests and real MCP stdio tests
cover integration without modifying users' host settings.
