"""Only active branches are included. Scripts resolve from the real plugin root."""
from .contracts import ROOT, encode

BOOT = """Locate t3-workflow via the real path of installed t3-branch-coordinator/SKILL.md (../..).
Before writing verify workspace, branch, baseline and dirty scope. Never push target or launch threads.
Initialize scripts/t3-workflow-state.sh with supplied meta as taskMeta plus actual taskThreadId.
For every model batch export T3_MODEL_WORKFLOW to its absolute STATE_FILE from the path command.
Reuse registered build outputs and repo test runner. Only the coordinator advances stages."""
BOOT_V3 = (BOOT + "\nUse English for all inter-agent messages, plans, reviews, incidents, and receipts; "
           "only the coordinator communicates with the user.")
PLAN = """Set stage1-planning. Trellis: /t3-tri-plan. Activate only when authorized. Otherwise obtain approved written
design and acceptance plan. Record taskDir or planDocRef. Planning-only: pause before activation
with decision.required.
When authorized, activate, commit the plan separately, recheck Trellis freshness (activated/done),
patch taskDir/planDocRef and planCommitSha. Require clean tree and check-stage-ready --for stage2.
Return stage.completed. STOP before implementation."""
PLAN_V2 = """Set stage1-planning. Trellis: /t3-tri-plan. Activate only when authorized. Otherwise obtain approved written
design and acceptance plan. Record taskDir or planDocRef. Planning-only: pause before activation
with decision.required (set "decisionKind": "plan-approval" in the incident JSON when requesting plan approval).
When authorized, activate, commit the plan separately, recheck Trellis freshness (activated/done),
patch taskDir/planDocRef and planCommitSha. Require clean tree and check-stage-ready --for stage2.
Return stage.completed. STOP before implementation."""
DIRECT = """Small direct only. Set stage2-implementing. Implement and verify all required evidence
on clean HEAD, no plan/TDD/CR loop. Follow references/delivery.md for final checks, authorized
publication and task.completed. Never auto-clean."""
APPROVAL = """Same context. Planning approval granted. Finish Stage 1 only. Activate, commit,
recheck freshness and patch implementationAuthorized=true plus plan refs. Verify stage2 readiness.
Return stage.completed. STOP before implementation."""


VISUAL = ("Visual gate: follow references/visual-gate.md. A completion, publication and push of this task needs a fresh Judge PASS "
          "or an approved waiver. Publish only with scripts/t3-visual-gate.py push.")
VISUAL_LAUNCH = ("First run scripts/t3-visual-gate.py status and repeat it while it reports marker_missing. " + VISUAL +
                 " Record the contract before stage2 readiness.")


STANDING_FACTS = (
    "For decision.required also add decisionCategory (references/standing-rules.md section 1), decisionEffects ([] or "
    "any of human-credential, separate-task, pr-merge, destructive, production-release) and optionActions (one per "
    "option: approve-plan or other) to the incident JSON, all three or none. State what the options really do. "
)


def _pr_prefix_note(pr_prefix):
    if not pr_prefix:
        return ""
    return f'PR title prefix required: {pr_prefix} (format PR title as "{pr_prefix} <title>").'


def message(command, launch=None, resolution=None, *, group_id=None, pr_prefix="", render_version=1,
            standing_facts=False, visual=False):
    if command["op"] == "stage.resume":
        return (encode(command) + "\nFrom installed t3-branch-coordinator's real skill root, run "
                'python3 -B ../../scripts/t3-flow.py context --request <request> --thread <your-id> '
                "using the absolute script path in your task worktree. Stop on error. Follow its instructions.")
    closing = receipt(command, group_id=group_id, render_version=render_version, standing_facts=standing_facts)
    if launch is not None:
        pr_note = _pr_prefix_note(pr_prefix)
        boot_card = BOOT_V3 if render_version >= 3 else BOOT
        if "standard" in launch:
            instruction = ("Standard only. Initialize stage2-implementing. Follow references/standard.md "
                           "through independent review and checkpoint before delivery. No stage switch.")
            parts = [encode(command), boot_card, encode(launch), instruction]
            if pr_note:
                parts.append(pr_note)
            if visual:
                parts.append(VISUAL_LAUNCH)
            parts.append(closing)
            return "\n".join(parts)
        plan_card = PLAN_V2 if render_version >= 2 else PLAN
        procedure = DIRECT if launch["meta"]["workflowTier"] == "small-direct" else plan_card
        if launch.get("routine") and launch["meta"]["hasTrellis"]:
            procedure += (" For a new Trellis task use commit-phase0 --routine. "
                          "After canonical assembly follow next-review. If risk rises, "
                          "switch to --strict and report before proceeding.")
        if launch.get("critical"):
            procedure += " Critical. Enforce full TDD, strict high-risk review and applicable recovery tests."
        parts = [encode(command), boot_card, encode(launch), procedure]
        if pr_note:
            parts.append(pr_note)
        if visual:
            parts.append(VISUAL_LAUNCH)
        parts.append(closing)
        return "\n".join(parts)
    if visual:
        closing = VISUAL + "\n" + closing
    if resolution:
        return "\n".join((encode(command), "Continue this stage only. Recheck side effects first. "
                          "No expansion of authority.", resolution,
                          closing))
    return "\n".join((encode(command), APPROVAL, closing))


def receipt(command, *, group_id=None, render_version=1, standing_facts=False):
    if group_id:
        # The recorded flag, not only the version, decides: version 3 dispatches prepared by released code lack the
        # sentence, and --retry must repeat their text byte for byte.
        facts = STANDING_FACTS if standing_facts and render_version >= 3 else ""
        if render_version >= 2:
            wake_step = (
                "pass --deliver to auto-wake the live active Dispatcher (if it emits a hostCall fallback, "
                "execute hostCall and run its ackCommand) — NEVER send raw results to a stale coordinator ID. "
                "Echo the emitted [t3-report:...] token verbatim in your final assistant reply. "
            )
            if command["channel"] == "output":
                return (f'Generate JSON and sidecar with scripts/t3-flow.py result '
                        f'--request {command["request"]} --thread <your-id> --deliver, return via t3_submit_output(json), '
                        f'{wake_step}'
                        f"{facts}For decisions/blockers/failures see references/incident.md. End turn.")
            return (f'Write and deliver the result sidecar with scripts/t3-flow.py result '
                    f'--request {command["request"]} --thread <your-id> --deliver, '
                    f'{wake_step}'
                    f"{facts}For decisions/blockers/failures see references/incident.md. End turn.")
        wake_step = (
            f'then resolve the live active Dispatcher with scripts/t3-flow.py group wake '
            f'--group {group_id} --kind result --task {command["task"]} --request {command["request"]} '
            'and call t3_thread_send(threadId=wake.threadId, mode="queue", '
            'clientRequestId=wake.clientRequestId, message=wake.message, freshContext=wake.freshContext) '
            "— NEVER send raw results to a stale coordinator ID. "
        )
        if command["channel"] == "output":
            return (f'Generate JSON and sidecar with scripts/t3-flow.py result '
                    f'--request {command["request"]} --thread <your-id>, return via t3_submit_output(json), '
                    f'{wake_step}'
                    f"{facts}For decisions/blockers/failures see references/incident.md. End turn.")
        return (f'Write the result sidecar with scripts/t3-flow.py result '
                f'--request {command["request"]} --thread <your-id>, '
                f'{wake_step}'
                f"{facts}For decisions/blockers/failures see references/incident.md. End turn.")
    channel = ("t3_submit_output(json)" if command["channel"] == "output" else
               't3_thread_send(mode:"queue") to coordinator')
    return (f'Return only via {channel}. Generate JSON with scripts/t3-flow.py result '
            f'--request {command["request"]} --thread <your-id>. '
            "For decisions/blockers/failures see references/incident.md. End turn.")


def context_card(command, projection, *, critical=False, recovery=False, routine=False, group_id=None, pr_prefix="",
                 render_version=1, standing_facts=False, visual=False):
    stage = command["stage"]
    text = (ROOT / "references" / f"stage{stage}.md").read_text(encoding="utf-8")
    if routine and stage == 3:
        text += ("\nFor a new CR state use init --routine --tier " + command["tier"] +
                 " only while the original risk assessment holds. Never downgrade existing state.")
    if critical:
        text += "\nCritical. Enforce full TDD and strict high-risk review."
    if recovery:
        text += "\nRequire a passed recovery test in verifiedTests as recovery:<test and evidence>."
    if pr_prefix and stage == 3:
        text += "\n" + _pr_prefix_note(pr_prefix)
    if visual:
        text += "\n" + VISUAL + (" Capture and judge the final commit before you report." if stage == 2 else
                                 " After a CR commit refresh record-calibration, and capture and judge again if the gate is stale.")
    return "\n".join([
        encode(projection), f'CR_LOOP_TIER={command["tier"]}', text,
        receipt(command, group_id=group_id, render_version=render_version, standing_facts=standing_facts),
    ])
