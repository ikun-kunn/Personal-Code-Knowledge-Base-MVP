# Project workflow

Before changing code, call the knowledge MCP tool `task_context` with the task and target path if it is connected. Otherwise run `python -m ckb index` and `python -m ckb context "<task>" --scope <target-path>`.
Read the cited rule cards and relevant implementations. Treat active rules as project conventions; draft and deprecated cards are background only.
When a new decision, pattern, or incident has lasting value, add a card under `.ckb/knowledge/` with a source or rationale.
After edits, run `python -m ckb check`, relevant tests, and reindex. Keep retrieved context limited to the task.

When the user explicitly starts an `@ckb` managed task (or requests the harness lifecycle), use its existing run and contract rather than creating another baseline. Fetch `harness_context` if the task context is not prepared; use `harness_pre_write`/`harness_post_write` in clients without native write hooks, and verify with `harness_finish`. A paused or review-required task needs an explicit resume; report the actual verification state, not merely the end of a chat turn. Do not start a harness task or run tests automatically for ordinary prompts.

This file describes the knowledge workflow. Project-specific naming, layering, error, test, and API conventions belong in active rule cards.
