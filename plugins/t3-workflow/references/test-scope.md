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
