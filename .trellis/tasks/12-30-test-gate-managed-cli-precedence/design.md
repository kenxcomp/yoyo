# Design

- `classify_segment` asks `_is_managed_cli(_executable_words(tokens))` first. `decide_segment` uses the same words, so both
  agree for every wrapper form.
- Only the words of the managed call itself are exempt. A pattern also saw what the shell runs beside it in the same
  segment, such as `t3-test-gate.py status <(run-tests.sh all)`. `_texts_beside` gives that to the patterns, in the forms
  that they read of any other command: as written, and without quotes, redirections and command prefixes. It blanks the
  words of the call and leaves the rest of the segment in place, also the quotes and other shell characters of these
  words, so a pattern matches there as it did before.
- The gate does not split these texts into commands. Two attempts to do so counted commands twice, followed directories
  that do not exist and lost patterns that span several commands.
- `expand_commands` misreads a few texts, for example `$'\''` or `case x in x)` in a nested part. Where the segment shows
  that, the patterns read all of it, as before this change. A managed run in such a text stays blocked.
- An anchored pattern finds a runner only as the first command of a nested part. It now finds some there that it missed
  before. A built-in detector finds none in a process substitution, as before.
- One accidental match is gone. The word split read `F=<(ls` as an assignment and dropped it, so `^run-tests.sh` matched
  the second command of the substitution in `F=<(ls; run-tests.sh all) t3-test-gate.py status`. To keep that match, the
  gate would have to block `<(cat run-tests.sh all)` too.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
