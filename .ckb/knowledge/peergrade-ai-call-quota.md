---
kind: decision
status: active
title: PeerGrade strict three total AI calls per review
summary: User confirmed TRD 4.4: all reserved attempts, including failures, timeouts and expired requests, count toward a hard total quota of three.
scope: peergrade-release-work*
---

On 2026-11-20 the user chose the literal TRD 4.4 rule, superseding RC1's three-success/nine-attempt interpretation. Count all `AICheck` reservations for the individual review task under the existing assignment lock before starting the model request. Successful, failed, timed-out, still-running and expired reservations permanently consume one slot; there is no refund or retry over the limit. Existing records beyond three are preserved, but new attempts are rejected. Authorization/status/evidence validation and unavailable model configuration must reject before reserving an attempt. No model call occurs when the quota is exhausted.

The response exposes remaining attempts (clamped to zero on legacy records); the frontend refreshes quota after both success and failure. Disabling AI detection never disables saving a draft or manually submitting a review. Keep teacher dashboard counts and historical records unchanged, and verify sequential success/failure mixes, concurrent failures, stale reservations and legacy excess. Source: technical requirement document section 4.4, explicit user choice on 2026-11-20, `peergrade-release-work/app.py` and `peergrade-release-work/tests/test_regressions.py`.
