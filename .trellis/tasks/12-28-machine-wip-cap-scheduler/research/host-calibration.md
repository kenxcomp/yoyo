# Host calibration (plan step 1)

Checked on the live host with sample data. IDs and paths are left out. The calibration created two schedules, two threads and two worktrees. The schedules are deleted, the threads are archived (no tool deletes a thread), and the clean worktrees and their branches are removed.

| Question | Result |
| --- | --- |
| Does an unbound schedule open its own thread? | Yes, in the project of its creator. The runs were started with `run_scheduled_task_now`. The firing after an interval was not observed. |
| Can the run find its schedule by title and delete it? | Yes. `list_scheduled_tasks` found one entry, `delete_scheduled_task` deleted it, and none was left. |
| Can a deleted thread still have an active run? | No. In the installed server the deletion cancels every active run, its attempts and its unsettled start effects. This was read in the application code, not tried live. So `thread_not_found` may release a lease. |
| Shape of that answer | `{"_tag": "OrchestratorMcpFailure", "code": "thread_not_found", "message": "…"}`, read live. The host gives the same code for a wrong ID or a thread of another environment, so an observation must name the exact recorded thread and environment. |
| Fallback acknowledgment of a wake | `hostCall` and then `ackCommand` worked twice during Stage 1. |

New fact: without `freshSession`, each run of an unbound schedule gets a new thread and also a new worktree with a branch. With `freshSession: true` all runs share one thread and one worktree, and each run starts with a fresh session. Two runs confirmed this.

Refinement: the arming call sets `freshSession: true`. The design says that each run opens its own thread. One shared recovery thread serves the same purpose, is still bound to no Coordinator or Dispatcher, and does not pile up worktrees every 15 minutes. No stop condition of the plan applies.
