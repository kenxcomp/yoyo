# Fix rank-6 lock-order violation during reconcile.confirm for Standard delivery receipts

Approved Standard task. Plan digest `cb85e9be8abcb49aa60c6cc586cd17307ed0bdf353d87a42b6fe660e372abdf5`.
Discovered live in Kenotex 1.6.3 group `g-fbc787f949a0` (cross-repo handoff `xh-bbb5f85192b619b088b9412bceaac564`).

## Problem

Applying a confirmed human-direct Standard-tier delivery receipt via `reconcile.confirm` (`decision: apply`) fails with:
`lock order violation: cannot acquire standard_evidence while holding continuation_receipt`.

`reconcile.reconcile_receipt` acquires `continuation.slot_lock` (`continuation_receipt`, rank 6) around conflict verification and `delivery.apply_event_transition`, which for Standard-tier `task.completed` receipts calls `state.verify_success` -> `policy.standard.verify` -> `load_standard_evidence` -> `standard_evidence_transaction` (`standard_evidence`, also rank 6). `lock_rank_guard` strictly rejects `rank <= stack[-1][0]`.

## Decisions

1. Separate the lock-rank ordering in `plugins/t3-workflow/communication/group_store.py` so `standard_evidence` sits strictly below rank-6 leaf locks (`rank 7`) as the innermost terminal leaf lock, preserving the full strict global lock hierarchy (`workflow_state -> project_enable -> autonomous_session -> repo_groups -> group -> task -> standing_rules -> rank-6 leaf locks -> standard_evidence`) without weakening any deadlock guarantee.
2. Audit all rank-6 leaf lock call sites in `plugins/t3-workflow/communication/` (and `policy/`, `standing/`, `wip/`, `autonomous_audit/`) to confirm no other sibling rank-6 nested lock collision exists.
3. Add a focused RED-to-GREEN regression test reproducing `reconcile.confirm` (`decision: apply`) on a Standard-tier delivery receipt and proving it fails before the fix with the exact rank-6 lock-order violation and succeeds cleanly after the fix, plus unit tests covering the strict rank-6 / rank-7 lock hierarchy.

## Out of scope

Do not weaken global lock-order enforcement for unrelated locks. Do not modify any Kenotex repository files or group state. Preserve all existing JSON schemas and `group_store` invariants.
