---
kind: pattern
status: active
title: PeerGrade full synthetic read and write load verification
summary: Use ten isolated demo accounts to measure actual writes and verify published evidence and drafts, not just pre-seeded reads.
scope: peergrade-release-work*
---

TRD 11.1 requires ordinary business API responses within two seconds on the demonstration load, and 11.3 requires reasonable handling of network failures, repeat clicks and reloads. `tests/check_release.py` now measures ten-account read cycles plus a real write workflow (teacher creates an assignment; nine students submit; teacher starts allocation; eighteen review drafts are saved, restored and submitted; teacher publishes; nine students read feedback). Only the disposable assignment's submission deadline is moved for test time advancement. Each request is measured in-process against the 2000 ms threshold, and `--out` writes an exclusive new JSON receipt. Results are not public load measurements.

The frontend component tests exercise rejected fetch/retry/double invocation, and local browser verification uses a controlled one-request abort, one delayed retry and a fresh login in an isolated synthetic database. It checks preserved text/evidence, request deduplication, renewed session persistence and teacher counts. Source: TRD 11.1/11.3/T14, `peergrade-release-work/tests/check_release.py`, `peergrade-release-work/frontend/tests/app.test.js`.
