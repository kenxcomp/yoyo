# Yoyo · Trellis

Use Trellis for task records in this repository. The [repository map](../CLAUDE.md) identifies the three plugin owners and verification commands. This installation uses the project-local CLI without platform hooks.

## Authorization and Completion

A backlog entry records scope. Leave planning requests in `planning` until execution is authorized. For a task managed by [Tri-Plan](../plugins/t3-tri-plan/references/plan-protocol.md), resume with /t3-tri-plan and follow its Phase 6 activation and freshness checks. A ready plan can be delivered without activating it. Never hand-edit protocol receipts.

## Phase Index

- Plan with `python3 -B .trellis/scripts/task.py list` and the relevant task's `prd.md`. The [Phase 4 task map](tasks/12-15-yoyo-phase-4/prd.md) lists dependencies and acceptance criteria.
- Execute within the selected plugin's boundaries and the authorized workflow.
- Verify and record the result. Journal and archive auto-commits are disabled.

## Phase 1: Plan

#### 1.0 Create task

Use `python3 -B .trellis/scripts/task.py create "<title>" --slug <slug> --no-start` for backlog items. Use `--parent <parent-dir>` for independently verifiable child tasks. Link prerequisites explicitly.

#### 1.1 Requirement exploration

Record the user goal, scope, constraints and observable acceptance criteria in `prd.md`. Before starting complex work, prepare the design in `design.md` and execution and verification steps in `implement.md`.

#### 1.2 Research

Compare the installed plugin, the target branch and concurrent work. Keep reusable findings in the task's research directory. Exclude raw private observations, paths and session identifiers from shared documents.

#### 1.3 Configure context

Keep `implement.jsonl` and `check.jsonl` focused on relevant specifications and research. Run `python3 -B .trellis/scripts/task.py validate <task-dir>`.

#### 1.4 Activate task

Check `python3 -B .trellis/scripts/task.py current --source` and the session context before activation. Use Tri-Plan for tasks it owns. For a native task use `task.py start` only with an authorized scope and valid session identity.

#### 1.5 Completion criteria

Confirm scope, dependencies, acceptance checks and rollback before implementation.

## Phase 2: Execute

#### 2.1 Implement

Follow the task's approved plan and the owning plugin's protocol. Keep the workflow, planning and review states separate.

#### 2.2 Quality check

Run scoped checks from [CLAUDE.md](../CLAUDE.md) and respect the [review protocol](../plugins/t3-cr-loop/references/review-protocol.md) for bound rounds. Preserve failed and missing evidence as such.

#### 2.3 Rollback

Use the approved rollback path. Keep unrelated edits and in-flight receipts intact.

## Phase 3: Finish

#### 3.2 Debug retrospective

Record unresolved causes, evidence limits and remaining user impact when relevant.

#### 3.3 Spec update

Keep affected plugin contracts and user documentation aligned. Record durable decisions in the appropriate ADR.

#### 3.4 Commit changes

Check the diff and preserve the existing index. Commit or publish only within the requested scope.

#### 3.5 Wrap-up reminder

Report checks and remaining risks. Archive completed tasks only when appropriate. Review parent acceptance separately from child completion.
