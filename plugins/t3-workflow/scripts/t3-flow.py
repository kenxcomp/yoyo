#!/usr/bin/env python3
"""Generate T3 arguments and verify results. No provider calls or Git mutations."""
import argparse
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "model-settings"))
from batches import host_selection, receipt_path
from settings import Settings
from communication import cards, delivery, evidence, state
from communication.contracts import decode, encode, require, validate
from communication.store import transaction
from observability import record
from policy import dispatch, routing, standard, tdd
from policy.preferences import read_preferences


def read(path):
    return decode(Path(path).read_bytes() if path != "-" else sys.stdin.buffer.read())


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
    return p


def measure(r, kind, direction, payload, *, role="coordinator", outcome="ok"):
    cmd = r["command"]
    record(project=r["project"], coordinator=r["coordinator"], task=r["task"], event_id=cmd["request"],
           stage=cmd["stage"], kind=kind, direction=direction, payload=payload, result=outcome,
           role=role, run=r.get("run"), batch=r["batch"], attempt=r.get("attempt", 1))


def worker(root, args, head, current):
    meta = current["taskMeta"]
    task = meta["modelConfig"]["_routing"]["task"]
    with transaction(root, meta["coordinatorThreadId"], task, write=args.op == "checkpoint") as r:
        cmd = r["command"]
        require(args.request == cmd["request"] and args.thread == r["thread"] == meta["taskThreadId"]
                and str(root) == r["worker"] and not r.get("event"), "unbound or closed request")
        if args.op == "checkpoint":
            require(r.get("run") and r.get("authorized"), "unbound or unauthorized checkpoint")
            state.check_checkout(root, r, head)
            state.check_owner(root, r, current)
            require(state.snapshot(root, "stage3") == (head, current), "state changed during checkpoint")
            settings = Settings(root, r["coordinator"], task)
            result = standard.checkpoint(r, current, args.proof, head,
                                         lambda batch, role: delegate_selection(settings, batch, role))
            return result, r
        if args.op == "context":
            stage = cmd["stage"]
            require(stage in (2, 3), "not a fresh handoff")
            checked = state.check_transition(r, stage)
            card = cards.context_card(cmd, state.project(checked, "stage" + str(stage)),
                                      critical=r.get("strategy") == "critical", recovery=r.get("recoveryTest"),
                                      routine=r.get("routine", False))
            measure(r, "script", "in", card, role="host")
            return card
        event = {k: cmd[k] for k in ("v", "stage", "task", "request")}
        event["head"] = head
        if args.incident:
            extra = read(args.incident)
            require(set(extra) <= {"event", "summary", "options", "recommendation", "retryable"},
                    "invalid incident fields")
            event.update(extra, evidenceRef="incident")
        else:
            final = r["direct"] or "standard" in r or cmd["stage"] == 3
            ref = "delivery" if final else ("plan" if cmd["stage"] == 1 else "calibration")
            event.update(event="task.completed" if final else "stage.completed", evidenceRef=ref)
            state.verify_success(r, event)
        validate("event", event)
        measure(r, "result", "out", event, role="host")
        return event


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


def coordinator(root, args, r, event):
    if args.op == "status":
        require(r, "no request")
        return {k: r[k] for k in ("command", "host", "batch", "attempt", "thread", "run",
                                  "worker", "event", "receivedHead", "strategy", "assessmentStatus",
                                  "standard", "review", "routine", "freshContext") if k in r}
    host = [args.environment, args.project]
    if args.op == "prepare":
        config, selection = host_batch(root, args)
        launch = read(args.launch) if args.launch else None
        route = None
        if launch is not None:
            if args.retry:
                dispatch.configure(launch, None, retry=r)
            else:
                keys = Settings(root, args.coordinator, args.task).keys
                prefs = read_preferences(keys)["effective"]
                route, args.comparison = dispatch.configure(launch, prefs)
                require(not route.get("highRisk") or args.tier == "high-risk", "risk requires high-risk CR")
        payload = delivery.prepare(root, r, config=config, selection=selection,
                                   observed=read(args.selection) if args.selection else None,
                                   coordinator=args.coordinator, task=args.task, host=host,
                                   batch=args.batch, stage=args.stage, tier=args.tier,
                                   launch=launch, fresh_context=args.fresh_context,
                                   retry=args.retry, approve=args.approve_plan, channel=args.channel,
                                   resolution=Path(args.resolution).read_text() if args.resolution else None)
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
                            publication=read(args.publication) if args.publication else None)


def observe(args, r, result, event):
    # Only a persisted gate is a success. Never count failed saves or duplicate events.
    if args.op == "prepare":
        if args.retry:
            measure(r, "recovery", "in", None)
        elif r["command"]["op"] == "task.start":
            measure(r, "start", "out", None)
        if getattr(args, "comparison", None):
            routing.record(r["project"], r["coordinator"], r["task"], args.comparison)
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


def main(args):
    if args.op == "validate":
        validate(args.kind, read(args.file))
        return {"valid": True}
    root = Path.cwd().resolve()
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
    if args.op in ("project", "context", "result", "evidence", "checkpoint"):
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
            standard.quality(committed, args.proof)
            return result
        return worker(root, args, head, current)
    with transaction(root, args.coordinator, args.task, write=args.op != "status") as r:
        event = read_result(args, r) if args.op == "consume" else None
        result = coordinator(root, args, r, event)
    observe(args, r, result, event)
    return result


if __name__ == "__main__":
    try:
        output = main(parser().parse_args())
        print(output if isinstance(output, str) else encode(output))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError,
            subprocess.TimeoutExpired) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        sys.exit("t3-flow: " + reason)
