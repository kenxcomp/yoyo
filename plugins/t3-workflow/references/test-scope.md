# Selecting tests by impact

The Host can project an existing test plan or runner inventory into a temporary
JSON file. Keep the project's actual IDs and module boundaries. This optional
helper only selects IDs. It never starts a runner, changes a
test gate or certifies coverage.

| Field | Ownership and meaning |
| --- | --- |
| `unit` | Blue tests implementation details such as ordering, state transitions or geometry. |
| `integration` | Red tests new **and retained** business outcomes through observable inputs and outputs. |
| `special` | Required checks such as real keyboard, cross-platform or performance scenarios. Red defines business expectations and the Host coordinates execution. |
| `static` | Project-required architecture or static checks. Passing them cannot prove user behavior. |

Each module declares its active `integration` IDs explicitly, using `[]` only
when there are none. Other arrays default to empty. A shared scenario may occur
in several modules under the same kind. `dependsOn` lists the modules a caller
uses. Copy the current task's Red IDs into `expectedTestIds` for task verification
(integration or special only). Keep the contract's new, preserved and intentionally
changed outcomes distinct when deciding which scenarios must first fail.

```json
{
  "modules": {
    "store": {"integration": ["Store/reopen"]},
    "card": {
      "dependsOn": ["store"],
      "unit": ["Card/geometry"],
      "integration": ["Card/undo", "Card/dragAndReopen"]
    },
    "editor": {"dependsOn": ["card"], "integration": ["Editor/restore"], "special": ["Editor/ime"]},
    "capture": {"integration": ["Capture/handoff", "Capture/append"]},
    "calendar": {"integration": ["Calendar/reschedule"]}
  },
  "expectedTestIds": ["Card/undo", "Capture/handoff"]
}
```

```bash
scope="$PLUGIN_ROOT/scripts/t3-test-scope.py"
python3 -B "$scope" focused --input "$INVENTORY" --changed card --failed Capture/handoff
python3 -B "$scope" task-full --input "$INVENTORY" --changed card --changed store
python3 -B "$scope" release --input "$INVENTORY"
```

- **Focused** uses this patch's changed modules, all transitive consumers and
  the exact failed IDs. The example retains drag and editor coverage while
  rerunning the failed handoff without pulling in every capture test.
- **Task-full** uses cumulative impact since the task baseline and adds all
  declared Red IDs, even outside those modules. Include shared callers, old
  behaviors and uncovered semantic dependencies when identifying impact.
- **Release** selects integration, special and static checks across the supplied
  inventory. Compare it with the full module list first. Include cross-module
  cases and any additional checks required by the project's release policy.
  A feature PR does not require the release selection.

For projects with path ownership, include e.g. `"paths":["src/Card","tests/Card"]`
on a module. Supply `--base "$BEFORE_SHA"` for a patch or the task's reviewed
base for cumulative scope. The helper maps both sides of moves and includes
staged, unstaged and non-ignored untracked files. Staged changes still count
even if an unstaged edit reverses them. Use exact repo-relative paths, including
all impacted owners of shared paths. Unmapped files stop automatic selection.
Add semantic impact with `--changed`. Without a reliable map assess the full
diff manually and supply the affected modules explicitly.

For focused or task-full selections repeat `--changed` or `--failed` once per value. Output `affected` lists modules
and `tests` groups deduplicated IDs by kind. Treat IDs as data, never shell code.
Use the project runner with its existing scope and authorization rules. If the
selection exceeds the allowed scope, reconcile that scope before execution.
Check the actual executed IDs and results against the requested selection.

Missing mappings, stale references or conflicting kinds can invalidate selection.
If attribution is uncertain, include the enclosing suite or report the gap.
Do not discard mixed legacy suites, treat an incomplete inventory as all modules,
or count skipped checks as passing.

## Tests by risk class

Classify each part of a change by what it can break, not by its size or folder.

| Class | What belongs to it | Tests it needs |
| --- | --- | --- |
| **Core domain** | Database, sync, auth, recurrence, persistence, concurrency and local APIs | Full Red/Blue contract tests. Each new or changed outcome fails before the fix, or a mutation proves that its test can fail. |
| **UI polish** | Styling, animation, color, copy and localized layout that leave state, data, interaction rules and contracts as they are | Unit tests of pure functions where there is logic worth testing, plus screenshots or interaction evidence from the real app. If the task card names the [visual gate](visual-gate.md), the gate supplies that evidence. |

- In a mixed change the core rule applies to the core part. Any other change follows
  the normal rules of its execution tier.
- UI polish needs no mutation cycle. Do not build a host-rendered pixel-sampling
  harness only to satisfy a review. Snapshot tests that the target repository
  already requires stay valid.
- A review finding about tests alone does not block UI polish. In every class a test
  that damages real data or an external system is judged by that damage.

### Obsolete UI tests

A change that removes or redesigns UI lists every layout, pixel or snapshot test of
the old UI in its plan. Each entry has an owner, one of `remove`, `rewrite` or `keep`,
and a reason. For example, `PanelLayoutTests/oldSidebar`, owner Red, `remove`, the
sidebar is gone. Entries marked `remove` or `rewrite` change together with the UI.
Entries marked `keep` stay and still pass. Calibration checks each entry. A test of
behavior that survives is never removed with them: keep it, or rewrite it against
the new UI. Red owns integration entries and Blue owns unit entries.

## Host audit and evidence reuse

Use the existing Host path lists as a private JSON file, outside the checkout.
For example, `{"implementation":["src/edit.swift"],"unit":["tests/edit.swift"],"integration":["tests/undo.swift"]}`.
Include Blue unit fixtures with unit paths and Red fixtures with integration paths.
Omitted files stay Host-only. Never send peer paths or proof to a delegate.
From the task worktree check each terminal delegate's actual commit before applying it.

```bash
flow="$PLUGIN_ROOT/scripts/t3-flow.py"
python3 -B "$flow" audit-patch --role blue --candidate "$BLUE_SHA" --paths "$PATHS"
python3 -B "$flow" audit-patch --role red --candidate "$RED_SHA" --paths "$PATHS"
```

For a serial fix supply `--before "$BEFORE_SHA"` and the current committed HEAD as candidate.
These checks verify ancestry and literal net paths. The Host still checks ownership,
worktree identity, clean state, and patch contents, including mixed-file edits.

Keep new or changed behavior IDs in taskMeta.expectedTestIds. Keep old passing
scenarios in the module inventory. After committing Red alone, compare its exact
tree against postRedHead. Both commits must descend from the frozen contract. Only use the following optional shortcut when the Host
has inspected the original runner output, verified a clean Red checkout during
the run, every intended assertion, and the exact environment (toolchain, platform,
dependency versions, fixtures outside Git, runner options and relevant state).
Use an opaque fingerprint for the environment. Never include secrets.

```bash
python3 -B "$flow" reuse-red --candidate "$RED_SHA" --evidence "$PROOF" --environment "$ENV_DIGEST"
```

PROOF has `head` (full Red commit), `command` (exact taskMeta.testCommand),
`environment` and `outcomes` (one entry per expected ID, e.g.
`{"Card/undo":"assertion-failed"}`). A true comparison establishes matching
inputs only. If evidence is uncertain, unavailable, mismatched or not cheaper to
verify, run the Red-only check. Always verify merged behavior on the Blue result.

## Baselines, iteration and release

On large replacements, migrations or uncertain previous behavior, verify only the
relevant old behavior on a working pre-change version. Prefer existing trusted
evidence. For a necessary authorized broad planning diagnostic use the existing
`grant-override --allow-planning-baseline --reason ...` in planning, before
replacing the implementation. When local metrics are enabled, each actual test
run records its scope, outcome and duration. Record old failures and owners separately. Never
promote a planning diagnostic to a final receipt.

Stage 2 defaults to focused verification. Reserve `unlock-final --purpose stage2-final`
for an explicit independent project acceptance requirement after all delegates
settle. Do not schedule this as a second mandatory gate. At CR closure reuse
eligible clean exact-version results only if all required inputs and coverage
match. Reconcile actual IDs and unresolved transfers before signing off.
Release selection runs on the authorized candidate only. It grants no permission
to publish or to bypass platform constraints, shared locks or runner policies.

## Heavy builds

Archives, exports and Release builds wait for the final gate of the Host, like a full
suite. The test gate defers them in the hook, in `check` and in `run`. A child delegate
never runs one.

| Command | Decision |
| --- | --- |
| `xcodebuild` with `archive` or `-exportArchive` | Heavy |
| Any `xcodebuild` build or test action with an explicit Release configuration, also `Release-Prod` or `App.Release` | Heavy. A Release test stays a test and counts as one. |
| Debug and default builds, information queries, `clean` alone, a dry run | As before |
| `Production`, `Staging`, `AppStore` and other project names, `swift build`, `cargo build --release` | As before. Add a pattern if one of them is expensive in your project. |

Two optional lists in `.t3-test-policy.json` and `~/.config/t3-workflow/test-policy.json`
hold regular expressions for other tools. `releaseBuildPatterns` is for release and
distribution work and `heavyBuildPatterns` for cost of any other kind. Both have the same
effect and the same limits as the existing lists. They match the command without its
redirections, so the name of a log makes no build. The older lists also match the text as
you wrote it. The flags of a custom runner also count in front of the executable, such as
`--toolchain` of `xcrun`. A trusted `allowCommands` entry frees a command for Host and
child, also a heavy one.

The gate reads `$(...)`, backticks, `<(...)` and `>(...)` as one argument each. The words in
them never change what the outer command is. Commands in `$(...)` and backticks are
checked as commands of their own. A nested part ends too early at a `case` pattern such as
`a)`, so write `(a)` there. In a text that names `xcodebuild`, nothing in a comment is a
command.

```json
{"heavyBuildPatterns": ["^make bundle\\b"], "releaseBuildPatterns": ["^fastlane (beta|release)\\b"]}
```

`check --json` answers with `heavyReason` (`xcode`, `heavy-pattern`, `release-pattern` or
null) and `evidenceKind` (`build` or `verification`). A blocked command names the way out:
`unlock-final` and then `run -- <command>` after convergence, or `grant-override` for one
build before it. The printed command can be copied. If it says `<the same command>`, a managed
run cannot start the blocked form, or your shell still has to expand a part such as `$HOME`.

A build proves no behavior. Its pass goes to `testGate.buildRuns`, never to
`verifiedFullRuns`, so it cannot satisfy `verify-final-gate --require-verified`. A failed
build needs a diagnosis like a failed test. A later pass of the same build resolves it. A
build can correct a malformed build, but not a failed test (`CORRECTION_KIND_MISMATCH`).
`record-full-failure`, `--corrected-command` and `--target-command` read the command itself,
also in `<command> | tee log`, with a redirection, behind `command -p` or in `sh -c`. A
managed run still refuses these forms, so run the plain command to settle the failure. If a
text has several commands that count, its failure is recorded for the whole text, and a
correction or a target is refused (`AMBIGUOUS_COMMAND`).
The same build is refused twice on one HEAD, also while a failed test of the same command is
open, because no build resolves that failure. After a repo-wide pass, name a different
build with `unlock-final --allow-repo-wide --target-command '<command>'`.

## Time limits of a run

`t3-test-gate.py run` ends a command that hangs, with and without a final gate. Each limit
is a whole number of seconds from 0 to 86400, and 0 switches that limit off.

| Limit | Flag in front of `--` | Variable | Policy key | Default |
| --- | --- | --- | --- | ---: |
| Time without output | `--quiet-timeout` | `T3_TEST_GATE_QUIET_TIMEOUT` | `quietTimeoutSeconds` | 600 |
| Total time | `--wall-timeout` | `T3_TEST_GATE_WALL_TIMEOUT` | `wallTimeoutSeconds` | 1800 |

The first source that names a limit wins: the flag, the variable, `projects.<key>` in the
user policy, `.t3-test-policy.json` (in a governed task the version at `expectedBaseSha`),
`default` in the user policy, the built-in value. An invalid value in any of them stops the
run before it starts (`TIMEOUT_CONFIG_INVALID`). The limits do not change the identity of a
suite.

**Waiting for a build slot.** A line `[xcodebuild-guard] waiting for build slot` on stderr
holds back the time without output for 150 seconds, and each further one renews this. The
total time continues. A warning that the lock holder looks stalled is recorded, but it
neither protects the run nor sends a signal to the holder.

**When a limit is reached,** the process group gets `SIGTERM`, two seconds later `SIGKILL`.
The run prints one line `[T3_TEST_GATE_TIMEOUT]` with the reason, the limits, the processes
and the last output, and exits with 124. A command that returns 124 by itself is an ordinary
failure. A final-gate run loses its lease and needs a diagnosis, which cannot be
`invocation-error`. A planning baseline needs none. `status` lists the last 20 in
`timedOutRuns`.

Choose the limits for your suites:

- Two suites of more than 15 minutes each that wait for the same build slot can exceed 1800
  seconds together. Raise `--wall-timeout` for them.
- `xcodebuild -quiet` and similar flags can print nothing for a long time. Raise
  `--quiet-timeout` or leave the flag out.
- `XCODEBUILD_GUARD_QUIET=1` or a redirected stderr hides the lines of the guard, so a wait
  for a slot then counts as silence.
- A runner that starts many suites, such as `run_isolation_acceptance.py`, needs higher
  limits or 0.

| Message | Meaning and next step |
| --- | --- |
| `[T3_TEST_GATE_TIMEOUT]` with `groupOutcome` `incomplete` or `stateConfirmation` `unconfirmed` | Processes are left, or the end could not be stored. Run the printed `abort-run` command first. With `unconfirmed`, then look in `status` for a diagnosis that is still needed. |
| `[T3_TEST_GATE_OUTPUT_DROPPED]` or `droppedBytes` | The reader of the output was too slow, and the oldest output was left out. The result is not affected. |
| `[T3_TEST_GATE_WATCH]` | The activity in `status` is older than usual. The run and its limits continue. |
| `[T3_TEST_GATE_WARNING]` | Both limits of a final-gate run are off. Somebody has to watch it. |

`reset --confirm` refuses a task state with an active run. End the run with
`abort-run --kill` first. `--force` archives the state anyway and ends no process.

A command under a limit runs in its own session and writes into pipes, so it cannot use the
terminal for job control or password prompts. Without a final gate, `--quiet-timeout 0
--wall-timeout 0` keeps the terminal of the caller. It also ends with its reader, as in
`t3-test-gate.py run -- <command> | head`. A final-gate run continues, because its output is
evidence. `SIGTERM`, `SIGINT` and `SIGHUP` of the
runner are passed on, `SIGHUP` not under `nohup`. If the runner of such an ungoverned
command gets `SIGKILL`, its command continues without supervision and without a record.
Without an active timeout or cancellation, a run still settles on the exit of its leader
within the bounded pipe-drain window even if background descendants linger in the group (so
background helpers do not delay a normal pass). Once a timeout or cancellation triggers, the
entire verified process group — including descendants surviving an exited leader — is
terminated.

## Runs that are ended automatically

A managed run (`t3-test-gate.py run`) whose result nobody needs any more is ended in two cases:

- **Newer state.** `unlock-final`, `grant-override` or the next `run` finds a live run of
  another HEAD. It checks everything else first, ends that run and goes on. A live run of
  the same HEAD still refuses with `RUN_ALREADY_IN_PROGRESS`.
- **Pause.** A `decision.required` report of `t3-flow.py result` revokes the lease and ends
  the run that existed before the report. The report, its wake and its exit status do not
  change. The resumed task unlocks again.

The run gets `SIGTERM`, two seconds later `SIGKILL`, and the whole operation takes six
seconds at most. It prints `[T3_TEST_GATE_CANCELLED]` and exits with 42. A cancelled run is
neither a pass nor a failure and needs no diagnosis. `status` lists the last 20 in
`cancelledRuns`. Only a process group that is proven to be the recorded one gets a signal.

| Message | Meaning and next step |
| --- | --- |
| `PAUSE_IN_PROGRESS` | A report is being written. Wait a moment and retry. |
| `CANCELLATION_INCOMPLETE` | The time limit ended. Retry, or use `abort-run --kill`. |
| `RUN_ALREADY_IN_PROGRESS` | A run of this HEAD is active, or the ownership of an older one is not proven. Wait, or use `abort-run`. |
| `ACTIVE_RUN_PROCESS_ALIVE` | Plain `abort-run` clears only a run that has ended. `abort-run --kill` ends it. |
| `ACTIVE_RUN_UNVERIFIED` | Nothing was signalled. Inspect the processes with the printed `ps` command, end them yourself, then use plain `abort-run`. |
| `[T3_TEST_GATE_NOT_STARTED]` | The run could not be recorded, so the command did not start. The lease is kept. Retry. |
| `[T3_TEST_GATE_RUN_CLEARED]` | Someone cleared the record while the command ran. There is no result. |
| `[T3_PAUSE]` in stderr of `result`, `consume` or `reconcile` | No pause was opened, or one can still be open. The report itself is valid. The line says whether `abort-run --kill` is needed. |

New optional keys of `testGate` are `buildRuns`, `cancelledRuns`, `timedOutRuns` and
`pause`. Leases and runs carry `issuedRevision`, runs also `runnerStart`, `groupStart`,
`cancel` and `watch`, and diagnoses `evidenceKind`, `timeoutStatus` and `timeout`. The files in `t3-pause-claims` of the Git directory are empty and
belong to the reports of ungrouped tasks. Leave them in place.

### Limits

- (a) A process that has left the recorded process group is not ended. Between the proof
  and the signal remains the small gap that POSIX has.
- (b) A command that ends by itself just before its cancellation is recorded counts as
  cancelled. This costs one repeated run.
- (c) A run without a recorded start identity, for example from an older version, is never
  signalled. End it yourself and then use `abort-run`.
- (d) A plugin version from before these keys cannot work on a task state that has them. It
  refuses the state, names the key and changes nothing. Finish or retire such tasks before
  you go back.
- (e) A failure that an older version recorded is not satisfied or corrected by a build. A
  new HEAD resolves it.
- (f) If the claim file of an ungrouped pause cannot be found or created, for example on a
  full disk, the report is still published. Its repetition after the disk has recovered can
  then end a run of the same worktree that was started in between.

### Upgrade order

Both plugins ship together. An old `abort-run --kill` sends its signals before it notices
the new keys, so no old copy may stay in use.

1. Let the managed runs of all worktrees end, or end them with the old version. Repeat a
   diagnosed failure that still needs a pass on its HEAD.
2. Install `t3-workflow` and `t3-cr-loop` for every harness on the machine. Check each
   target with `install-skills.sh --check --with-hooks` and compare the script path of the
   installed test-gate hooks with the new one.
3. Restart sessions that still use the old skill or hook path. Only then start new runs or
   add one of the new pattern or timeout keys to a shared base. An older loader drops the
   whole policy file that contains one.

To switch the timeouts off, set both to 0 and keep the new version. To go back to a version
without them, let all runs end, settle timed out runs with `abort-run --kill`, record the
open diagnoses and remove the timeout keys from shared policies. Then check that the old
version reads the remaining task states (see limit d).
