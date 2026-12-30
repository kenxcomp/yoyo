# Implementation

1. Confirm the order of `_is_managed_cli`, `allowCommands`, the tier patterns, `customRunners` and the wrapper prefixes.
2. Move the recognition to the front of `classify_segment` and keep `decide_segment` consistent.
3. Cover all four kinds of patterns with unit tests and `PreToolUse` hook tests: managed run allowed, and raw, chained,
   nested and spoofed commands blocked. An independent tester repeats this from the business rules.
4. Run the affected test-gate and observation-isolation suites, calibrate, get one independent review, pass the Standard
   checkpoint and open a PR against `main` without a merge.
