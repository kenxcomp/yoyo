# Managed test-gate calls come before project patterns

Approved Standard task. Plan digest `63a666f3068e37e90b0be8c5a14703bd91ea74b424a79dd6a67afc9931d5c378`.
The decisions were settled in the cross-repo handoff `xh-2bc220815ccf7fbf2f32436ce091ba67`.

## Problem

A project can define `customRunners`, `repoWidePatterns`, `taskFullPatterns` or `focusedPatterns`. A pattern that is not
anchored also matches the text behind `--` in `python3 -B <plugin>/scripts/t3-test-gate.py run -- <runner>`. The hook then
refuses the managed run with `FINAL_GATE_REQUIRES_MANAGED_RUN`, which is the command that this message asks for. With a
valid lease nobody can run the suite.

## Decisions

1. The exact script position of `t3-test-gate.py` is recognized before every project pattern, also behind wrappers such
   as `env FOO=1` and `command`. The result is `("non-test", "t3-test-gate", 0, "")`.
2. A name of the script in an argument gives nothing free. Chained commands and nested shell parts stay segments of
   their own and stay blocked.
3. Inside `run`, the lease, clean tree, diagnosis and heavy-build checks stay as they are. Raw runner commands stay blocked.

## Out of scope

Lease, clean tree, diagnosis and heavy-build rules, and every module other than `policy/test_gate.py` and its tests.
