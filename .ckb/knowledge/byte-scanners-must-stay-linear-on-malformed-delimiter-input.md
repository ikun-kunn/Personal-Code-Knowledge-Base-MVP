---
kind: decision
status: active
title: Byte scanners must stay linear on malformed delimiter input
summary: Collect delimiter positions once and binary-search them; never re-scan the remaining suffix per opening delimiter in byte-level scanners.
scope: ckb/**
---

## Decision (2026-11-27)

Byte-level scanners must not re-scan the remaining suffix for each opening delimiter. Three successive defects in the Vue interpolation mask (CODE_REVIEW.md R5, CODE_REVIEW_ROUND2.md N1, CODE_REVIEW_ROUND3.md N3) all came from per-opener `find`/`search` calls: quadratic when no closing delimiter exists, and quadratic again when every closer sits behind a `</template>`. A flag caching only the "no closer anywhere" case does not close the family.

The mask in `ckb/lang_vue.py` now collects all `}}` positions once (advancing by one byte to keep overlap semantics) and all `</template>` match starts once, lazily on the first opener, then uses `bisect_left` per opener. Overall cost is O(n log n) for any input. A `</template>` match cannot contain a `}` byte, so comparing match starts against the closing position is strictly equivalent to the previous bounded regex search; masking semantics (byte and newline preservation, no masking across an apparent closing block, reliability downgrade) are unchanged.

Regression tests must assert scale, not a loose time budget: compare a 10x input against the small-input time (see `tests/test_vue.py` MaskingRegressionTests). Keep per-opener semantics tests (a blocked opener must not disable later independent openers) and overlapping-closer semantics.

## Source and verification

- `CODE_REVIEW_ROUND3.md` N3: a 200KB blocked-closer input took ~5s before the fix.
- Differential check: 28 edge cases plus 4000 random token compositions produced byte-identical `(masked, reliable)` results between the old and new implementations.
- After the fix: 20/80/200KB blocked-closer inputs run in ~0.004/0.016/0.040s; a 1.3MB multi-block adversarial input runs in ~0.17s.
- `ckb/lang_vue.py`, `tests/test_vue.py`.
