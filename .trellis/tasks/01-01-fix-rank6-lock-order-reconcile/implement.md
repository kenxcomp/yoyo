# Implementation

1. Audit all rank-6 leaf lock call sites across `plugins/t3-workflow/` and verify `reconcile_receipt` -> `standard_evidence` is the sole nested rank-6 lock collision.
2. Add a RED regression test in `plugins/t3-workflow/tests/test_reconcile.py` reproducing `reconcile.confirm` (`decision: apply`) on a Standard-tier delivery receipt that validates Standard evidence, confirming it fails before the fix with `lock order violation: cannot acquire standard_evidence while holding continuation_receipt`.
3. Update `LOCK_RANKS["standard_evidence"]` to `7` in `plugins/t3-workflow/communication/group_store.py` and sync stale rank docstrings/references.
4. Add explicit lock-order enforcement assertions verifying `continuation_receipt (6) -> standard_evidence (7)` succeeds while `standard_evidence (7) -> continuation_receipt (6)` and all sibling rank-6 / higher-rank inversions still raise `lock order violation`.
5. Run the RED test -> confirm GREEN, run independent RED verification and full `plugins/t3-workflow/tests` suite, calibrate, obtain independent `CR_REVIEWER` sign-off, pass Standard checkpoint, and open a PR targeting `main` without auto-merging.
