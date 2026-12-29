# Yoyo for T3 Code

## Repository map

- [T3 Workflow](plugins/t3-workflow/README.md) owns the model settings panel, branch coordination, design handoff, Red/Blue TDD, autonomous mode with its audit panel and [standing rules](plugins/t3-workflow/references/standing-rules.md), task cleanup, [coordinator retirement](plugins/t3-workflow/references/coordinator-cleanup.md), [lead rotation](plugins/t3-workflow/references/lead-rotation.md), [peer inquiry](plugins/t3-workflow/references/peer-inquiry.md) between coordinators, the [machine-wide cap for coding Workers](plugins/t3-workflow/references/wip-cap.md), the optional [Kerrigan hub](plugins/t3-workflow/references/kerrigan.md), the loopback [Native UI Bridge](plugins/t3-workflow/references/native-ui-bridge.md) for a separate embedded frontend and [read-only workflow reports](plugins/t3-workflow/references/insights.md).
- [T3 Tri-Plan](plugins/t3-tri-plan/README.md) owns independent proposals, blind judging, design review and Trellis activation.
- [T3 CR Loop](plugins/t3-cr-loop/README.md) owns review rounds and the local stop, local merge and PR workflows.

See [ADR 001](docs/agent-architecture.md) for stage authority, evidence and recovery, and [ADR 002](docs/execution-policy.md) for strategy, recommendations and shadow evaluation.

## Plugin layout

The [marketplace](.agents/plugins/marketplace.json) points to plugin roots. Each root contains its version and discovery metadata in `.codex-plugin/plugin.json`, skill entry points in `skills/<name>/SKILL.md`, and an installer in `scripts/install-skills.sh`. Keep installer lists in sync with the skill directories. Resolve script paths from the real skill directory because installs use symlinks.

Keep [English](README.md) and [Chinese](README_CN.md) getting-started instructions in sync. Use sample data for screenshots. Keep private panel URLs, local paths and provider configuration out of published assets.

## Verification

Run the relevant suites from the repository root.

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
python3 -B -m unittest discover -s plugins/t3-workflow/recommendations
node --test plugins/t3-workflow/model-settings/test_i18n.mjs
node --test plugins/t3-workflow/tests/test_autonomous_panel_web.mjs
python3 -B plugins/t3-workflow/benchmarks/replay.py verify-baseline
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
bash plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
bash plugins/t3-workflow/scripts/test-t3-handoff.sh
bash plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh
bash plugins/t3-cr-loop/scripts/test-t3-cr-state.sh
bash plugins/t3-cr-loop/scripts/test-t3-cr-standing.sh
python3 -B plugins/t3-cr-loop/scripts/test-cr-contributions.py
python3 -B -m unittest discover -s plugins/t3-workflow/tests
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_native_bridge*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/observability
python3 -B -m unittest discover -s plugins/t3-workflow/retry
python3 -B -m unittest discover -s plugins/t3-workflow/benchmarks
python3 -B plugins/t3-tri-plan/scripts/test-blind-v2.py
bash plugins/t3-cr-loop/scripts/test-t3-cr-context.sh
```

The acceptance runner starts each of these suites under a HOME with collection on and fails if one writes into its observation store. The full run can take hours. Select suites by name for a quick check.

```bash
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py test_policy test_quality
```

To test installation without changing active skills, pass `--target` with a temporary directory to the installer, then use the same target with `--check` and `--uninstall`.
