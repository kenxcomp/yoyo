#!/usr/bin/env python3
"""Generate T3 arguments and verify results. No provider calls or Git mutations."""
import argparse
import functools
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "model-settings"))
from autonomous import hints
from batches import host_selection, receipt_path
from settings import Settings
from buildoutputs import cli as build_outputs, discovery
from communication import cards, continuation, delivery, evidence, group_cli, group_commands, groups, settlement, state
from communication.contracts import decode, encode, require, validate
from communication.store import Busy, peek, transaction
from observability import record
from observability.store import collection_enabled
from policy import dispatch, pause_fence, routing, standard, tdd
from policy.preferences import read_launch_preferences
from visualgate import gate, waiver
from wip import Waiting, cli as wip_commands, flow as wip_flow
from wip.delivery import Note

# The answer of an operation that has printed its report itself. None is an ordinary answer and prints as null.
PRINTED = object()


def read_raw(path):
    return Path(path).read_bytes() if path != "-" else sys.stdin.buffer.read()


def read(path):
    return decode(read_raw(path))


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="op", required=True)
    for name in ("prepare", "bind", "consume", "status"):
        c = commands.add_parser(name)
        c.add_argument("--coordinator", required=True)
        c.add_argument("--task", required=True)
        if name == "status":
            continue
        c.add_argument("--project", required=True, help="T3 project ID")
        c.add_argument("--environment", default="local")
        c.add_argument("--group", help="project group ID (required for grouped v2 writes)")
        c.add_argument("--dispatcher-thread", help="active Dispatcher thread ID for grouped v2 fence")
        c.add_argument("--epoch", type=int, help="active Dispatcher epoch for grouped v2 fence")
        c.add_argument("--command-id", help="claimed Main-Window commandId for command-driven v2 writes")
        if name == "prepare":
            c.add_argument("--launch", help="initial brief JSON file")
            c.add_argument("--batch", required=True)
            c.add_argument("--selection", help="idle thread's observed modelSelection JSON file")
            c.add_argument("--stage", required=True, type=int, choices=(1, 2, 3))
            c.add_argument("--tier", choices=("high-risk", "standard", "ui-light"))
            c.add_argument("--channel", choices=("message", "output"), default="message")
            c.add_argument("--fresh-context", action="store_true", help="reset Host context on a stage change")
            c.add_argument("--retry", help="unbound original request ID only")
            choices = c.add_mutually_exclusive_group()
            choices.add_argument("--approve-plan", action="store_true")
            choices.add_argument("--resolution", help="file with confirmed recovery instructions")
            c.add_argument("--visual-gate", action="store_true", help="activate the visual gate with this resolution")
            c.add_argument("--visual-approval", help="ungrouped waiver approval: user-confirmed or an AD- entry")
            c.add_argument("--pause-event", help="received decision.required event JSON of the waiver pause")
            c.add_argument("--visual-session", help="autonomous session of the AD- entry")
        else:
            c.add_argument("--thread", required=True)
            c.add_argument("--run", required=True)
            if name == "bind":
                c.add_argument("--worker", required=True)
                c.add_argument("--selection", help="actual launch modelSelection JSON file")
                c.add_argument("--request", required=True)
            else:
                c.add_argument("--channel", choices=("message", "output"), required=True)
                c.add_argument("--result", required=True)
                c.add_argument("--publication", help="observed PR and remote ref JSON file")
                c.add_argument("--status", required=True, help="observed T3 run status")
                c.add_argument("--idle", action="store_true", help="observed settled, no pending work")
    for name in ("context", "result", "checkpoint"):
        c = commands.add_parser(name)
        c.add_argument("--request", required=True)
        c.add_argument("--thread", required=True)
        if name == "checkpoint":
            c.add_argument("--file", required=True)
        if name == "result":
            c.add_argument("--incident", help="exception-specific JSON fields")
            c.add_argument("--human-direct", action="store_true", help="publish human-direct continuation candidate")
            c.add_argument("--op-key", help="caller-retained unique operation key for --human-direct")
            c.add_argument("--receipt-id", help="explicit receiptId for read-only frozen replay")
            c.add_argument("--pr-published", action="store_true", help="publish independent PR milestone receipt")
            c.add_argument("--deliver", action="store_true", help="attempt atomic wake delivery after writing receipt")
            c.add_argument("--no-send", action="store_true", help="disable external wake delivery (hostCall fallback)")
    c = commands.add_parser("audit-patch", help="check a frozen TDD role path list against a delegate commit")
    c.add_argument("--role", choices=("blue", "red"), required=True)
    c.add_argument("--candidate", required=True)
    c.add_argument("--paths", required=True)
    c.add_argument("--before", help="pre-fix HEAD for a serial repair")
    c = commands.add_parser("reuse-red", help="compare a verified Red receipt after the Red-only merge")
    c.add_argument("--evidence", required=True)
    c.add_argument("--candidate", required=True)
    c.add_argument("--environment", required=True)
    c = commands.add_parser("project")
    c.add_argument("--role", required=True, choices=("coordinator", "blue", "red"))
    c = commands.add_parser("evidence")
    c.add_argument("--markdown", action="store_true")
    c = commands.add_parser("validate")
    c.add_argument("kind", choices=("command", "event"))
    c.add_argument("file")
    group_cli.register_group_parser(commands)
    return p


def measure(r, kind, direction, payload, *, role="coordinator", outcome="ok"):
    cmd = r["command"]
    record(project=r["project"], coordinator=r["coordinator"], task=r["task"], event_id=cmd["request"],
           stage=cmd["stage"], kind=kind, direction=direction, payload=payload, result=outcome,
           role=role, run=r.get("run"), batch=r["batch"], attempt=r.get("attempt", 1))


def _emit_worker_delivery_meta(root, *, group_id, task_id, res, wake_kind, args):
    rid = res["receiptId"]
    pdig = res["payloadDigest"]
    rstate = res.get("receiptState") or ("consumed" if res.get("alreadyConsumed") else "actionable")
    if rstate == "actionable":
        # The task lock is released, so the group record can be read, and a settlement can already have closed the new
        # receipt too. Nobody waits for it then. A wake that is on its way is answered as `superseded_by_settlement`.
        entry = ((groups.find_group(root, group_id=group_id, strict=False) or {}).get("tasks") or {}).get(task_id)
        if settlement.is_superseded(entry, res.get("record"), rid):
            rstate = "superseded_stale"
    meta = {
        "receiptId": rid,
        "payloadDigest": pdig,
        "replayed": bool(res.get("replayed")),
        "alreadyConsumed": bool(res.get("alreadyConsumed")),
        "receiptState": rstate,
        "reportAttestation": continuation.format_report_attestation(group_id, rid, pdig),
    }
    if getattr(args, "deliver", False) or getattr(args, "no_send", False):
        if rstate == "consumed":
            meta["delivery"] = {"status": "already_acked", "reason": "already_consumed", "receiptId": rid}
        elif rstate != "actionable":
            meta["delivery"] = {"status": "skipped", "reason": f"receipt_{rstate}", "receiptId": rid}
        elif res.get("alreadyConsumed"):
            meta["delivery"] = {"status": "already_acked", "reason": "already_consumed", "receiptId": rid}
        else:
            from communication import transport
            meta["delivery"] = transport.deliver_worker_wake(
                root, group_id=group_id, task_id=task_id, receipt_id=rid,
                receipt_digest=pdig, wake_kind=wake_kind,
                request_id=(res.get("record") or {}).get("request") or getattr(args, "request", None),
                no_send=bool(getattr(args, "no_send", False)),
            )
    elif rstate == "actionable" and not res.get("alreadyConsumed") and hints.needs_dispatcher(root, group_id):
        # The receipt is written, so a pause either saw it or its intent is seen here. The lead then needs a message.
        meta["delivery"] = hints.wake_dispatcher(root, group_id=group_id, task_id=task_id, receipt_id=rid,
                                                 receipt_digest=pdig, wake_kind=wake_kind,
                                                 request_id=(res.get("record") or {}).get("request")
                                                 or getattr(args, "request", None))
    sys.stderr.write("T3_FLOW_DELIVERY_JSON=" + encode(meta) + "\n")


def worker(root, args, head, current):
    """The answer of `context` and `checkpoint`. For `result`, the stored report and a function that sends its wake."""
    meta = current["taskMeta"]
    route = meta["modelConfig"]["_routing"]
    task = route["task"]
    group_id = route.get("groupId")
    scope_coord = route["thread"] if group_id else meta["coordinatorThreadId"]
    # I-3 & I-9: grouped worker checkpoint NEVER writes to t3-flow-v1 (uses LOCK_SH + sidecar LOCK_EX).
    write_flow = (args.op == "checkpoint") and not group_id
    pending_delivery = None
    out_val = None
    with transaction(root, scope_coord, task, write=write_flow) as r:
        cmd = r["command"]
        if args.op != "result" or not group_id:
            require(args.request == cmd["request"] and args.thread == r["thread"] == meta["taskThreadId"]
                    and str(root) == r["worker"] and not r.get("event"), "unbound or closed request")
        else:
            require(args.thread == r["thread"] == meta["taskThreadId"] and str(root) == r["worker"],
                    "unbound worker thread or worktree")
            in_history = any(h.get("request") == args.request for h in (r.get("history") or []))
            require(args.request == cmd["request"] or in_history or bool(args.receipt_id),
                    "unknown request for task")
            if not (args.human_direct or args.pr_published or args.receipt_id or in_history):
                existing_normal = continuation.normal_result_path(root, group_id, task, args.request)
                if r.get("event") and not existing_normal.is_file():
                    require(False, "unbound or closed request")
        if args.op == "checkpoint":
            require(r.get("run") and r.get("authorized"), "unbound or unauthorized checkpoint")
            state.check_checkout(root, r, head)
            state.check_owner(root, r, current)
            require(state.snapshot(root, "stage3") == (head, current), "state changed during checkpoint")
            settings = Settings(root, r["coordinator"], task)
            result = standard.checkpoint(r, current, args.proof, head,
                                         lambda batch, role: delegate_selection(settings, batch, role),
                                         repo=root)
            return result, r
        if args.op == "context":
            stage = cmd["stage"]
            require(stage in (2, 3), "not a fresh handoff")
            checked = state.check_transition(r, stage)
            wake_target = None
            pr_prefix = r.get("prPrefix", "")
            if group_id:
                g = groups.find_group(root, group_id=group_id, strict=True)
                require(g is not None and g.get("status", "active") == "active"
                        and g.get("activeDispatcherThreadId"), "missing active group dispatcher")
                wake_target = g["activeDispatcherThreadId"]
                pr_prefix = g.get("prPrefix", "")
            card = cards.context_card(cmd, state.project(checked, "stage" + str(stage), wake=wake_target),
                                      critical=r.get("strategy") == "critical", recovery=r.get("recoveryTest"),
                                      routine=r.get("routine", False), group_id=r.get("groupId"),
                                      pr_prefix=pr_prefix,
                                      render_version=int(r.get("dispatchRenderVersion") or 1),
                                      standing_facts=bool(r.get("standingFactsCard")),
                                      visual=bool(r.get("visualGate")))
            measure(r, "script", "in", card, role="host")
            return card
        if group_id and args.op == "result":
            is_archived = (args.request != cmd["request"]) and any(
                h.get("request") == args.request for h in (r.get("history") or [])
            )
        else:
            is_archived = False
        if group_id and args.receipt_id:
            # Disk-kind-driven --receipt-id replay: NEVER infer wake_kind or output shape from CLI flags (C16).
            rpath, existing = continuation.find_receipt_by_id(root, group_id, args.receipt_id)
            require(rpath is not None and isinstance(existing, dict), "unknown receiptId for task")
            is_pub = rpath.stem.startswith(f"pub-{group_id}-") or existing.get("kind") == "pr.published"
            is_cont = rpath.stem.startswith(f"cont-{group_id}-") or existing.get("kind") == "continuation"
            kind_hint = "pr.published" if is_pub else ("continuation" if is_cont else "result")
            existing = continuation.validate_receipt_shape(existing, kind_hint=kind_hint)
            require(
                existing.get("groupId") == group_id
                and existing.get("taskId") == task
                and continuation._receipt_belongs_to_record_or_history(existing, r),
                "unknown receiptId for task",
            )
            rid = existing.get("receiptId") or rpath.stem
            if is_pub:
                pdig = existing.get("payloadDigest") or continuation.canonical_payload_digest(existing)
                stdout_payload = existing.get("stdoutPayload") or {
                    "kind": "pr.published", "groupId": group_id, "taskId": task,
                    "request": existing.get("request") or args.request,
                    "stage": existing.get("stage", cmd["stage"]),
                    "head": existing["head"], "prUrl": existing["prUrl"],
                    "branch": existing.get("branch") or r["branch"],
                    "targetBranch": existing.get("targetBranch") or meta["targetBranch"],
                    "receiptId": rid, "payloadDigest": pdig,
                }
                res = {
                    "path": str(rpath), "receiptId": rid, "payloadDigest": pdig,
                    "replayed": True, "alreadyConsumed": continuation._already_consumed_for_receipt(existing, r),
                    "record": existing, "stdout": stdout_payload,
                }
                pending_delivery = (res, "publication")
                out_val = res["stdout"]
            elif is_cont:
                pdig = existing.get("payloadDigest") or continuation.canonical_payload_digest(existing.get("event") or existing)
                res = {
                    "path": str(rpath), "receiptId": rid, "payloadDigest": pdig,
                    "replayed": True, "alreadyConsumed": continuation._already_consumed_for_receipt(existing, r),
                    "record": existing, "event": existing["event"],
                }
                pending_delivery = (res, "continuation")
                out_val = res["event"]
            else:
                pdig = existing.get("payloadDigest") or continuation.canonical_payload_digest(existing.get("event") or existing)
                res = {
                    "path": str(rpath), "receiptId": rid, "payloadDigest": pdig,
                    "replayed": True, "alreadyConsumed": continuation._already_consumed_for_receipt(existing, r),
                    "record": existing, "event": existing["event"],
                }
                pending_delivery = (res, "result")
                out_val = res["event"]
        elif group_id and is_archived:
            # Strict read-only replay for archived requests — NEVER fall through and write under cmd["request"] (C15).
            if args.pr_published:
                if args.human_direct:
                    require(isinstance(args.op_key, str) and args.op_key.strip(),
                            "archived --pr-published --human-direct replay requires --op-key or --receipt-id")
                    pp = continuation.pub_receipt_path(root, group_id, task, continuation.op_key_hash(args.request, args.op_key.strip()))
                    require(pp.is_file() and not pp.is_symlink(), "archived publication receipt not found")
                    existing = continuation.read_private_json(pp)
                    require(isinstance(existing, dict) and existing.get("taskId") == task and existing.get("groupId") == group_id,
                            "invalid archived publication receipt")
                else:
                    rdir = continuation.receipts_dir(root)
                    matches = []
                    if rdir.is_dir():
                        for pp in sorted(rdir.glob(f"pub-{group_id}-{continuation._task_dig(task)}-*.json")):
                            if pp.is_symlink():
                                continue
                            try:
                                d = continuation.read_private_json(pp)
                            except Exception:
                                continue
                            if isinstance(d, dict) and d.get("request") == args.request and not d.get("humanDirect"):
                                matches.append((pp, d))
                    require(len(matches) == 1, "archived publication receipt not found; pass --receipt-id")
                    pp, existing = matches[0]
                pub_res = {
                    "path": str(pp), "receiptId": existing.get("receiptId") or pp.stem,
                    "payloadDigest": existing["payloadDigest"], "replayed": True,
                    "alreadyConsumed": continuation._already_consumed_for_receipt(existing, r),
                    "record": existing, "stdout": existing["stdoutPayload"],
                }
                pending_delivery = (pub_res, "publication")
                out_val = pub_res["stdout"]
            elif args.human_direct:
                require(isinstance(args.op_key, str) and args.op_key.strip(),
                        "archived --human-direct replay requires --op-key or --receipt-id")
                cp = continuation.cont_receipt_path(root, group_id, task, args.request, args.op_key.strip())
                require(cp.is_file() and not cp.is_symlink(), "archived continuation receipt not found")
                existing = continuation.read_private_json(cp)
                require(isinstance(existing, dict) and existing.get("taskId") == task and existing.get("groupId") == group_id,
                        "invalid archived continuation receipt")
                pdig = existing.get("payloadDigest") or continuation.canonical_payload_digest(existing.get("event") or {})
                res = {
                    "path": str(cp), "receiptId": existing.get("receiptId") or cp.stem,
                    "payloadDigest": pdig, "replayed": True, "alreadyConsumed": True,
                    "record": existing, "event": existing["event"],
                }
                pending_delivery = (res, "continuation")
                out_val = res["event"]
            else:
                np, existing = continuation.find_active_normal_result(root, group_id, task, args.request, r)
                require(np is not None and isinstance(existing, dict), "archived result sidecar not found")
                require(existing.get("taskId") == task and existing.get("groupId") == group_id,
                        "invalid archived result sidecar")
                pdig = existing.get("payloadDigest") or continuation.canonical_payload_digest(existing.get("event") or {})
                res = {
                    "path": str(np), "receiptId": existing.get("receiptId") or np.stem,
                    "payloadDigest": pdig, "replayed": True, "alreadyConsumed": True,
                    "record": existing, "event": existing["event"],
                }
                pending_delivery = (res, "result")
                out_val = res["event"]
        elif group_id and args.pr_published:
            cr = current.get("crState") or {}
            require(meta.get("publishAuthorized") is True, "task is not publishAuthorized")
            require(cr.get("publishStatus") == "published", "crState.publishStatus is not published")
            pr_url = continuation.validate_pr_url(cr.get("prUrl"))
            gate.require_open(root, head, "publish", r)
            pub_res = continuation.publish_pr_milestone(
                root, group_id=group_id, group_scope_id=scope_coord, task_id=task,
                request_id=args.request, worker_thread=args.thread, stage=cmd["stage"],
                head=head, pr_url=pr_url, branch=r["branch"], target_branch=meta["targetBranch"],
                record=r, human_direct=bool(args.human_direct), op_key=args.op_key,
                receipt_id=None,
            )
            pending_delivery = (pub_res, "publication")
            out_val = pub_res["stdout"]
        else:
            event = {k: cmd[k] for k in ("v", "stage", "task", "request")}
            event["head"] = head
            standing_facts = None
            if args.incident:
                extra = decode(args.read_incident())
                if isinstance(extra, dict):
                    from standing.worker_facts import take_facts
                    standing_facts = take_facts(extra)
                require(set(extra) <= {"event", "summary", "options", "recommendation", "retryable", "decisionKind"},
                        "invalid incident fields")
                event.update(extra, evidenceRef="incident")
            else:
                final = r["direct"] or "standard" in r or cmd["stage"] == 3
                ref = "delivery" if final else ("plan" if cmd["stage"] == 1 else "calibration")
                event.update(event="task.completed" if final else "stage.completed", evidenceRef=ref)
                state.verify_success(r, event)
            validate("event", event)
            waiver.check_pause(event.get("options", []))
            if group_id:
                pub_pr = continuation.published_pr_url(current) if event["event"] == "task.completed" else None
                if args.human_direct:
                    res = continuation.publish_human_direct_event(
                        root, group_id=group_id, group_scope_id=scope_coord, task_id=task,
                        request_id=cmd["request"], worker_thread=args.thread,
                        op_key=args.op_key, event=event, record=r, receipt_id=args.receipt_id,
                        pr_url=pub_pr, standing_facts=standing_facts,
                    )
                    wkind = "continuation"
                else:
                    res = continuation.publish_normal_result(
                        root, group_id=group_id, group_scope_id=scope_coord, task_id=task,
                        request_id=cmd["request"], worker_thread=args.thread,
                        event=event, record=r, receipt_id=args.receipt_id,
                        pr_url=pub_pr, standing_facts=standing_facts,
                    )
                    wkind = "result"
                pending_delivery = (res, wkind)
                event = res["event"]
            measure(r, "result", "out", event, role="host")
            out_val = event
        if pending_delivery is not None:
            p_res, _p_wkind = pending_delivery
            if "receiptState" not in p_res and isinstance(p_res.get("record"), dict):
                p_res["receiptState"] = continuation.classify_receipt_state(
                    p_res["record"], r, receipt_id=p_res.get("receiptId"),
                    current_pr_url=continuation.published_pr_url(current),
                    current_head=head,
                )

    # Run outbound wake delivery & stderr attestation strictly OUTSIDE flow_store lock (I-20).
    def send():
        if pending_delivery is not None:
            res_obj, wkind = pending_delivery
            _emit_worker_delivery_meta(root, group_id=group_id, task_id=task, res=res_obj,
                                       wake_kind=wkind, args=args)

    return out_val, send


def _pause_slot(root, args, current):
    """Where a decision.required report of the current request is stored. None for every other report.

    The caller handles every failure. If its reason also concerns the report, the report itself refuses."""
    if not args.incident or args.receipt_id or args.pr_published:
        return None
    meta = current["taskMeta"]
    route = meta["modelConfig"]["_routing"]
    group_id, task, scope = route.get("groupId"), route["task"], route.get("thread")
    if group_id and args.request != (peek(root, scope, task).get("command") or {}).get("request"):
        return None
    incident = decode(args.read_incident())
    if not isinstance(incident, dict) or incident.get("event") != "decision.required":
        return None
    if not group_id:
        # Nothing is looked up that could fail or reach a time limit. The claim is taken only after `worker()` has
        # published, and for an ungrouped task that refuses everything but the open request of this thread and worktree.
        claim = pause_fence.claim_file(discovery.git_dir_of(root), args.request)
        return pause_fence.Slot("ungrouped", claim.name, None, None, claim)
    is_direct = bool(args.human_direct)
    op_key = args.op_key.strip() if is_direct and args.op_key else None
    if is_direct and not op_key:
        return None
    path = (continuation.cont_receipt_path(root, group_id, task, args.request, op_key) if is_direct
            else continuation.normal_result_path(root, group_id, task, args.request))
    place = dict(group_id=group_id, task_id=task, request_id=args.request)

    def is_free():
        now = peek(root, scope, task)
        return (args.thread == now.get("thread") == meta["taskThreadId"] and str(root) == now.get("worker")
                and continuation.is_pause_slot_free(root, now, op_key=op_key, **place))

    def holds_decision():
        return continuation.pause_slot_holds_decision(
            root, peek(root, scope, task), human_direct_receipt=path.stem if is_direct else None, **place)

    return pause_fence.Slot("human-direct" if is_direct else "normal", path.stem, is_free, holds_decision)


def run_result(args, *, root=None, system=None, checkpoint=None):
    """The whole `result` operation. It prints the report itself, because the work on a pause comes after that."""
    root = Path(root or Path.cwd()).resolve()
    head, current = state.snapshot(root)
    # Standard input can be read only once, and two readers need the incident.
    args.read_incident = functools.cache(lambda: read_raw(args.incident))

    def emit(report):
        value, send = report
        send()
        print(encode(value), flush=True)

    def is_decision(report):
        return isinstance(report[0], dict) and report[0].get("event") == "decision.required"

    return pause_fence.run_report(root, request=args.request, find_slot=lambda: _pause_slot(root, args, current),
                                  publish=lambda: worker(root, args, head, current), emit=emit,
                                  is_decision=is_decision, system=system, checkpoint=checkpoint)[0]


def delegate_selection(settings, batch, role):
    path = receipt_path(settings, batch)
    require(path.is_file() and not path.is_symlink(), "missing delegate batch receipt")
    data = read(path)
    require(type(data["version"]) is int and data["version"] == 1 and data["batch"] == batch
            and data["roles"] == [role] and len(data["targets"]) == 1
            and data["targets"][0]["role"] == role, "wrong delegate scope")
    slot = data["targets"][0]
    return {k: slot[k] for k in ("providerInstanceId", "model", "options")}


def host_batch(root, args):
    settings = Settings(root, args.coordinator, args.task)
    path = receipt_path(settings, args.batch)
    require(path.is_file() and not path.is_symlink(), "run panel.py batch --roles HOST first")
    data = read(path)
    require(type(data["version"]) is int and data["version"] == 1 and data["batch"] == args.batch and
            data["roles"] == ["HOST"] and len(data["targets"]) == 1 and
            data["targets"][0]["role"] == "HOST", "wrong HOST batch")
    config = data["modelConfig"]
    selection = host_selection(data)
    host = config["HOST"]
    options = {host["effortKey"]: host["effort"]} if host["effort"] else {}
    require(selection == dict(instanceId=host["provider"], model=host["model"], options=options),
            "inconsistent HOST selection")
    return config, selection


def read_result(args, r):
    require(r, "no request")
    host = [args.environment, args.project]
    event = None
    try:
        event = read(args.result)
        validate("event", event)
    except ValueError:
        if (args.run == r.get("run") and args.thread == r.get("thread") and host == r["host"]
                and args.channel == r["command"]["channel"] and args.idle
                and args.status == "completed" and "receipt" not in r):
            measure(r, "receipt", "in", event, outcome="invalid")
        raise
    return event


def coordinator(root, args, r, event, *, group=None, launch_obj=None, resolution_text=None,
                authorized_by=None, legacy_plan_confirmed=False, admit=None):
    if args.op == "status":
        require(r, "no request")
        out = {k: r[k] for k in ("version", "groupId", "groupScopeId", "targetRef", "stream", "prPrefix",
                                 "command", "host", "batch", "attempt", "thread", "run", "worker", "event",
                                 "receipt", "sidecarReceiptId", "pauseKind", "planGuard",
                                 "receivedHead", "strategy", "assessmentStatus", "standard", "review",
                                 "routine", "freshContext") if k in r}
        if r.get("version") == 2 and "standard" in r:
            ev = group_commands.load_standard_evidence(root, r)
            if ev.get("review"):
                out["review"] = ev["review"]
        return out
    host = [args.environment, args.project]
    if args.op == "prepare":
        config, selection = host_batch(root, args)
        launch = launch_obj if launch_obj is not None else (read(args.launch) if args.launch else None)
        res_txt = resolution_text if resolution_text is not None else (Path(args.resolution).read_text() if args.resolution else None)
        route = None
        if launch is not None:
            if args.retry:
                dispatch.configure(launch, None, retry=r)
            else:
                keys = Settings(root, args.coordinator, args.task).keys
                prefs = read_launch_preferences(keys)["effective"]
                # `configure` removes the coordinator's fields. The observation after the commit needs the originals.
                args.brief = dict(launch)
                route, args.comparison = dispatch.configure(launch, prefs)
                args.shadow = prefs["shadow"] or args.brief.get("strategy") == "auto"
                require(not route.get("highRisk") or args.tier == "high-risk", "risk requires high-risk CR")
        payload = delivery.prepare(root, r, config=config, selection=selection,
                                   observed=read(args.selection) if args.selection else None,
                                   coordinator=args.coordinator, task=args.task, host=host,
                                   batch=args.batch, stage=args.stage, tier=args.tier,
                                   launch=launch, fresh_context=args.fresh_context,
                                   retry=args.retry, approve=args.approve_plan, channel=args.channel,
                                   resolution=res_txt, group=group, authorized_by=authorized_by,
                                   legacy_plan_confirmed=legacy_plan_confirmed,
                                   command_id=args.command_id, activate=args.visual_gate, admit=admit,
                                   approval=dict(approval=args.visual_approval, session=args.visual_session,
                                                 pause_event=args.pause_event))
        if route:
            r.update(route)
        r["attempt"] = r.get("attempt", 0) + 1 if args.retry else 1
        return payload
    require(r, "no request")
    if args.op == "bind":
        return delivery.bind(root, r, host=host, request=args.request, thread=args.thread,
                             run=args.run, worker=args.worker,
                             observed=read(args.selection) if args.selection else None)
    return delivery.consume(r, event, host=host, thread=args.thread, run=args.run,
                            channel=args.channel, idle=args.idle, status=args.status,
                            publication=read(args.publication) if args.publication else None,
                            repo=root)


def observe_policy(args, r):
    """Record the policy event of an accepted initial prepare. No failure here can change the launch."""
    try:
        if args.retry or r["command"]["op"] != "task.start" or not collection_enabled():
            return
        scope = dict(project=r["project"], coordinator=r["coordinator"], task=r["task"])
        if r["version"] == 2:
            from policy import shadow
            shadow.publish(**scope, launch=args.brief, tier=args.tier, actual=r["strategy"])
            return
        comparison = args.comparison
        if comparison is None and args.shadow and "assessmentStatus" not in r:
            comparison = routing.evaluate(args.brief["risk"], r["strategy"], args.brief.get("reviewers", []))
        if comparison is not None:
            routing.record(**scope, comparison=comparison)
    except Exception:
        return


def observe(args, r, result, event):
    # Only a persisted gate is a success. Never count failed saves or duplicate events.
    if args.op == "prepare":
        if args.retry:
            measure(r, "recovery", "in", None)
        elif r["command"]["op"] == "task.start":
            measure(r, "start", "out", None)
        observe_policy(args, r)
        measure(r, "command", "out", result["message"])
        if "outputSchema" in result:
            measure(r, "schema", "out", result["outputSchema"])
        return
    if args.op != "consume":
        return
    if result["action"] == "delivered":
        measure(r, "gate", "in", None)
    if result["action"] != "duplicate":
        outcome = "failed" if r["event"] == "failed" else ("blocked" if result["action"] == "hold" else "ok")
        measure(r, "result", "in", event, outcome=outcome)


def check_activation(root, args, record, group=None):
    """--visual-gate and the payload of the claimed command must agree before anything is changed."""
    wanted = args.visual_gate
    held = record.get("event") in ("decision.required", "failed", "blocked")
    require(not wanted or (args.resolution and (record.get("visualGate") if args.retry else held)),
            "visual_gate_stage: --visual-gate needs --resolution for a held stage")
    if group is None or not args.resolution:
        return
    command_id = args.command_id or (record.get("authorizedBy") or {}).get("commandId")
    payload = group_commands.load_verified_frozen_command(
        root, group["groupId"], command_id, group["commands"][command_id]["digest"]).get("payload")
    require(not wanted or payload == gate.ACTIVATION,
            'visual_gate_payload_required: --visual-gate needs the command payload {"visualGate": "required"}')
    require(wanted or not (isinstance(payload, dict) and "visualGate" in payload),
            "visual_gate_flag_required: this command activates the visual gate, repeat prepare with --visual-gate")


def _finish_pause(args, r):
    """After the locks. A Worker that died after its report can have left its pause open."""
    if args.op == "consume":
        pause_fence.finish_after_commit(lambda: r.get("worker"))


def _wip_gate(root, args):
    if args.op != "prepare":
        return None
    args.wip = wip_flow.Gate(root, command_id=args.command_id)
    args.wip.sweep()
    return args.wip


def _wip_after(root, args, r, result, gate, *, group=None):
    """After the commit and all locks: the lease check before a payload, the binding, or the release (wip-cap.md)."""
    if gate:
        gate.confirm(r)
        return gate.note.attach(result)
    note = Note()
    if args.op == "bind":
        wip_flow.bound(note, root, r, group=group)
    else:
        wip_flow.finished(note, root, coordinator=args.coordinator, task=args.task)
    return note.attach(result)


def _run_flow(root, args):
    """A request that has to wait leaves the transaction without a write and answers with exit 0."""
    try:
        return _run_fenced_flow(root, args)
    except Waiting as waiting:
        return args.wip.note.attach(waiting.answer)
    except Exception:
        if getattr(args, "wip", None):
            args.wip.abort()
        raise


def _run_fenced_flow(root, args):
    """Enforce global lock order group.lock -> task.lock and dual-track write fence (I-1, I-10)."""
    if args.op == "status":
        with transaction(root, args.coordinator, args.task, write=False) as r:
            return coordinator(root, args, r, None)
    group_id = getattr(args, "group", None)
    # Check if an existing active group governs a new prepare launch (fail closed, never fall back to v1).
    if args.op == "prepare" and args.launch and not args.retry and not group_id:
        launch_preview = read(args.launch)
        target_branch = (launch_preview.get("meta") or {}).get("targetBranch")
        if target_branch:
            active_groups = groups.find_groups(root, target_ref=target_branch, active_only=True, strict=True)
            if active_groups:
                ids = ", ".join(
                    f"{g['groupId']}({g['stream']})" if g.get("stream") else g["groupId"]
                    for g in active_groups
                )
                require(False,
                        f"active project group(s) {ids} govern {target_branch}; "
                        "pass --group, --dispatcher-thread, --epoch, and --command-id")
    wip = _wip_gate(root, args)
    if not group_id:
        with transaction(root, args.coordinator, args.task, write=True) as r:
            require(r.get("version") != 2,
                    "grouped v2 task requires --group, --dispatcher-thread, and --epoch")
            if args.op == "prepare":
                check_activation(root, args, r)
            event = read_result(args, r) if args.op == "consume" else None
            result = coordinator(root, args, r, event, admit=wip and wip.admit)
        _finish_pause(args, r)
        if wip:
            wip.reserved = None  # The record is committed, so an error from here on cancels nothing.
        observe(args, r, result, event)
        return _wip_after(root, args, r, result, wip)
    # Grouped v2 write path: strictly acquire group.lock (rank 2) BEFORE task.lock (rank 3).
    require(args.dispatcher_thread and args.epoch is not None,
            "grouped flow write requires --dispatcher-thread and --epoch")
    meta_group = groups.find_group(root, group_id=group_id, strict=True)
    require(meta_group is not None, "unknown project group")
    require(args.coordinator == meta_group["groupScopeId"],
            "grouped flow --coordinator must equal immutable groupScopeId")
    launch_obj = read(args.launch) if (args.op == "prepare" and getattr(args, "launch", None)) else None
    resolution_text = Path(args.resolution).read_text() if (args.op == "prepare" and getattr(args, "resolution", None)) else None
    with groups.group_transaction(root, meta_group["targetRef"], stream=meta_group.get("stream"), write=False) as live_group:
        if wip:
            wip.group = live_group
        with transaction(root, args.coordinator, args.task, write=True) as r:
            if r:
                require(r.get("version") == 2 and r.get("groupId") == group_id,
                        "cannot mix legacy v1 record with grouped v2 write")
            event = read_result(args, r) if args.op == "consume" else None
            fence_meta = {}
            group_commands.check_flow_write_fence(
                live_group, r, op=args.op, group_id=group_id,
                dispatcher_thread=args.dispatcher_thread,
                epoch=args.epoch, command_id=args.command_id,
                stage=getattr(args, "stage", None),
                launch=True if launch_obj is not None else None,
                retry=getattr(args, "retry", None),
                approve=getattr(args, "approve_plan", False),
                resolution=getattr(args, "resolution", None),
                request_id=getattr(args, "request", None),
                worker_thread=getattr(args, "thread", None),
                run_id=getattr(args, "run", None),
                task_id=args.task, launch_obj=launch_obj,
                resolution_text=resolution_text, repo=root,
                event=event, channel=getattr(args, "channel", None),
                out_meta=fence_meta,
            )
            if args.op == "prepare":
                check_activation(root, args, r, live_group)
            result = coordinator(root, args, r, event, group=live_group,
                                 launch_obj=launch_obj, resolution_text=resolution_text,
                                 authorized_by=fence_meta.get("authorizedBy"),
                                 legacy_plan_confirmed=fence_meta.get("legacyPlanConfirmed", False),
                                 admit=wip and wip.admit)
    _finish_pause(args, r)
    if wip:
        wip.reserved = None
    observe(args, r, result, event)
    return _wip_after(root, args, r, result, wip, group=live_group)


def main(args):
    if args.op == "validate":
        validate(args.kind, read(args.file))
        return {"valid": True}
    root = Path.cwd().resolve()
    if args.op == "group":
        return group_cli.dispatch_group(root, args)
    if args.op in ("audit-patch", "reuse-red"):
        head, current = state.snapshot(root)
        meta, merge = current["taskMeta"], current["mergeState"]
        require(meta["implementationAuthorized"] and meta["workflowTier"] == "tdd"
                and current["stage"] in ("stage2-implementing", "stage3-cr-pr")
                and current["taskBranch"] == state.git(root, "branch", "--show-current"),
                "not an active TDD checkout")
        if args.op == "audit-patch":
            if args.before:
                require(head == args.candidate, "repair must match current HEAD")
            return tdd.audit_patch(root, args.role, args.before or merge["contractSha"],
                                   args.candidate, read(args.paths))
        return dict(reuse=tdd.reusable_red(root, args.candidate, merge["postRedHead"],
                    read(args.evidence), contract=merge["contractSha"],
                    ids=meta["expectedTestIds"], command=meta["testCommand"],
                    environment=args.environment))
    if args.op == "result":
        run_result(args, root=root)
        return PRINTED
    if args.op in ("project", "context", "evidence", "checkpoint"):
        head, current = state.snapshot(root)
        if args.op == "project":
            return state.project(current, args.role)
        if args.op == "evidence":
            dirty = state.git(root, "status", "--porcelain=v1", "--untracked-files=all",
                              "--ignore-submodules=none")
            result = evidence.index(head, current, dirty=bool(dirty))
            return evidence.render(result) if args.markdown else result
        if args.op == "checkpoint":
            args.proof = read(args.file)
            result, committed = worker(root, args, head, current)
            standard.quality(committed, args.proof, repo=root)
            return result
        return worker(root, args, head, current)
    return _run_flow(root, args)


if __name__ == "__main__":
    try:
        if sys.argv[1:2] and sys.argv[1] in build_outputs.COMMANDS:
            output = build_outputs.main(sys.argv[1:])
        elif sys.argv[1:2] == ["wip"]:
            output = wip_commands.main(sys.argv[2:])
        else:
            output = main(parser().parse_args())
        if output is not PRINTED:
            print(output if isinstance(output, str) else encode(output))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError,
            subprocess.TimeoutExpired) as exc:
        # Standing refusals are written for people; other subclasses may quote raw input.
        plain = type(exc) in (ValueError, Busy) or type(exc).__module__.startswith("standing.")
        reason = str(exc) if plain else type(exc).__name__
        sys.exit("t3-flow: " + reason)
