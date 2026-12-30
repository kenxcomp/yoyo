# Design

- `classify_segment` asks `_is_managed_cli(_executable_words(tokens))` first. `decide_segment` uses the same words, so both
  agree for every wrapper form.
- Until now a pattern also saw a runner in a process substitution beside a managed call, such as
  `t3-test-gate.py status <(run-tests.sh all)`. No pattern reads that text any more. `expand_commands` therefore turns each
  process substitution of a managed call into its own segment, as it already does for `$(...)` and backticks. Other
  commands keep their segments.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
