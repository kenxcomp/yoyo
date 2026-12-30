# Design

- `classify_segment` asks `_is_managed_cli(_executable_words(tokens))` first. `decide_segment` uses the same words, so both
  agree for every wrapper form.
- Until now a pattern also saw a runner in a process substitution beside a managed call, such as
  `t3-test-gate.py status <(run-tests.sh all)`. No pattern reads the text of a managed call any more, so the text of each
  process substitution is classified for that call. It is not expanded into segments: review round 1 showed that this
  counts nested commands twice and follows directories that do not exist.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
