# Design

- `classify_segment` asks `_is_managed_cli(_executable_words(tokens))` first. `decide_segment` uses the same words, so both
  agree for every wrapper form.
- Until now a pattern also saw a runner in a process substitution beside a managed call, such as
  `t3-test-gate.py status <(run-tests.sh all)`. The patterns still read the whole text of each process substitution, in
  the forms that they read of any other command: as written, and without quotes, redirections and command prefixes. So
  what they blocked there stays blocked. The gate does not split that text into commands. Two attempts to do so counted
  commands twice, followed directories that do not exist and lost patterns that span several commands.
- An anchored pattern finds a runner only as the first command of a process substitution. It now finds some there that it
  missed before. A built-in detector finds none in it, as before.
- One accidental match is gone. The word split read `F=<(ls` as an assignment and dropped it, so `^run-tests.sh` matched
  the second command of the substitution in `F=<(ls; run-tests.sh all) t3-test-gate.py status`. To keep that match, the
  gate would have to block `<(cat run-tests.sh all)` too.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
