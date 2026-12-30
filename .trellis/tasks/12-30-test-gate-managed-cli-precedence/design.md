# Design

- `classify_segment` asks `_is_managed_cli(_executable_words(tokens))` first. `decide_segment` uses the same words, so both
  agree for every wrapper form.
- Until now a pattern also saw a runner in a process substitution beside a managed call, such as
  `t3-test-gate.py status <(run-tests.sh all)`. The patterns still read the whole text of each process substitution, so
  what they blocked there stays blocked. The gate does not parse that text. Two attempts to split it into commands
  counted commands twice, followed directories that do not exist and lost patterns that span several commands.
- An anchored pattern or a built-in detector does not find a runner inside a process substitution. That was so before,
  beside a managed call and in every other command, and is no part of this change.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
