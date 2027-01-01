# Design

## Lock-Site Audit

Audited every acquisition of all 8 rank-6 locks in `plugins/t3-workflow/`:
- `continuation_receipt` (`continuation.py:slot_lock`): called by `publish_normal_result`, `publish_human_direct_event`, `publish_pr_milestone`, `assert_no_receipt_conflict` (no nested locks), and `reconcile.reconcile_receipt` (holds `group(3) -> task(4) -> continuation_receipt(6)`, then calls `delivery.apply_event_transition` -> `state.verify_success` -> `policy.standard.verify` -> `load_standard_evidence` -> `standard_evidence`).
- `standard_evidence` (`group_receipts.py:standard_evidence_transaction`): pure terminal leaf lock; only reads/writes `standard-*.json` and invokes `git rev-parse <head>^{tree}` during checkpoint. Never acquires any other lock.
- `cleanup_receipt` (`cleanup_correction.py:receipt_lock`): reads/writes/renames cleanup receipt files only. Zero nested locks.
- `wake_ack` (`continuation.py:write_wake_ack`): lockless `find_receipt_by_id` + `atomic_write_json`. Zero nested locks.
- `hook_state` (`lead_turns.py:122`, `policy/stop_guard.py:82,536,678`): lockless `find_group` + atomic file writes. Zero nested locks.
- `kenotex_binding` (`kenotex_signal.py:39`): `atomic_write_json` only. Zero nested locks.
- `confirm_receipts` (`autonomous_audit/confirmations.py:63`): reads/writes confirmation JSON only. Zero nested locks.
- `wip_registry` (`wip/storage.py:262`): reads/writes registry + mirror JSON only. Zero nested locks.

## Fix

- Move `"standard_evidence"` from rank `6` to rank `7` in `LOCK_RANKS` (`plugins/t3-workflow/communication/group_store.py`).
- Deadlock freedom is preserved strictly: every acquisition enforces `rank > stack[-1][0]`. `standard_evidence` (rank 7) cannot acquire any lock at rank `<= 7` (including itself, `continuation_receipt`, any other rank-6 leaf, or ranks `-1..5`), and no rank-6 lock can acquire another rank-6 lock.
- Keeping `continuation.slot_lock` held across `assert_no_receipt_conflict` + `delivery.apply_event_transition` + flow commit in `reconcile.py` preserves slot-level serialization against concurrent receipt writes without introducing any TOCTOU gap.
- Update stale rank docstrings/comments in `group_store.py`, `group_receipts.py`, `reconcile.py`, `continuation.py`, `kenotex_signal.py`, and `references/communication.md`.
