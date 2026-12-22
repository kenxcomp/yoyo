"""Offline text traffic from deterministic fixtures. Never sends a request to T3."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import sys
from uuid import NAMESPACE_DNS, uuid5

from fixtures import BASE, CASES, FINAL, IMPLEMENTED, PLAN, SELECTION, fill, templates
from roles import HERE, REVISION, compact, planning, review_rounds, synthesis

sys.path.insert(0, str(HERE.parent))
from communication import cards, contracts, evidence, state
from observability.report import summarize
from observability.store import observation


class Trace:
    def __init__(self, case):
        self.case = case
        self.rows = []
        self.stage = 1
        self.now = case.starts_at
        self.runs = Counter()
        self.add("start", "coordinator", None)
        self.cards = Counter()
        self.bodies = {}

    def add(self, kind, role, payload, direction="in", result="ok", attempt=1):
        self.rows.append(observation(
            project="demo", coordinator="C1", task=self.case.name, event_id=str(len(self.rows)), kind=kind,
            run=f"{self.case.name}-{role}-{self.runs[role]}", timestamp_ms=self.now, role=role,
            stage=self.stage, payload=payload, direction=direction, result=result, attempt=attempt))

    def send(self, kind, sender, receiver, body, *, retry=False):
        if kind in ("prompt", "command"):
            self.runs[receiver] += 1
        if retry:
            self.add(kind, sender, body, "out", "timeout")
            self.add("recovery", sender, "No run found. Retry with original ID.")
        self.add(kind, sender, body, "out", attempt=2 if retry else 1)
        self.add(kind, receiver, body, attempt=2 if retry else 1)

    def roles(self, baseline, plan, rounds):
        if self.stage == 1 and self.case.trellis:
            for role, count, prompt, schema, reply in plan:
                for slot in range(count):
                    phase, name = {"designer": ("p1", "candidate-" + "abc"[slot]),
                                   "judge": ("p2a", "judge"),
                                   "reviewer": ("p3", f"slot-{slot}")}[role]
                    run = f"run-{phase}-1700000000-100-100"
                    cid = sha256(f"{run}:1:1:{name}:a1".encode()).hexdigest()[:24]
                    marker = f"[tri-plan:{run}:g1:og1:{name}:a1:cidtri-{cid}]\n"
                    if not slot or (not baseline and role != "reviewer"):
                        self.add("read" if baseline else "script", "host", marker + prompt)
                    self.send("prompt", "host", role, marker + prompt)
                    if schema:
                        self.add("schema", role, schema)
                    if role in ("judge", "reviewer"):
                        for draft in plan[0][4]:
                            self.add("read", role, draft)
                    if role == "reviewer":
                        self.add("read", role, synthesis(baseline))
                    raw = reply[slot] if role == "designer" else reply
                    self.send("receipt", role, "host", raw)
                    self.add("tool", "host", raw, "out")
                    if not baseline and role == "judge":
                        self.add("script", "host", "VERIFIED=1\nRESULT_SHA256=" + "e" * 64 + "\n")
        if self.stage == 2 and self.case.trellis:
            workflow = self.case.state(2)
            workflow["stage"] = "stage2-implementing"
            for role in ("red", "blue"):
                brief = ("Own worktree only. No sibling refs. Commit cleanly and return head, "
                         "worktree, branch, changed files. ")
                brief += ("Only test_view.py, report each failing ID on stub." if role == "red"
                          else "Implement view.py only, verify compile.")
                fields = ({"contractSha": "e" * 40, "goal": "空标题提示"} if baseline
                          else state.project(workflow, role))
                if baseline and role == "red":
                    fields.update(testCommand="python3 -m unittest test_view", expectedTestIds=["View.empty"])
                if not baseline:
                    self.add("script", "host", fields)
                self.send("prompt", "host", role, brief + compact(fields))
                self.send("receipt", role, "host", dict(worktreePath="/fixture/" + role, branch=role,
                          headSha="e" * 40, changedFiles=["test_view.py" if role == "red" else "view.py"],
                          summary="View.empty RED" if role == "red" else "compile OK"))
        if self.stage == 3:
            for index, (card, context, result) in enumerate(rounds):
                if baseline:
                    self.add("read", "host", card)
                for _ in range(1 if index else 3):
                    if not baseline:
                        self.add("script", "host", card)
                    self.send("prompt", "host", "reviewer", card)
                    self.add("read", "reviewer", context)
                    self.send("receipt", "reviewer", "host", result)
                    self.add("tool", "host", result, "out")

    def stage_card(self, channel, old, approval):
        stage, case = self.stage, self.case
        baseline = channel == "baseline"
        cmd = dict(v=1, op="decision.resolved" if approval else ("task.start" if stage == 1 else "stage.resume"),
                   stage=stage, head=[BASE, PLAN, IMPLEMENTED][stage-1], request=str(uuid5(NAMESPACE_DNS, f"{case.name}-{stage}-{approval}")),
                   task=case.name, tier=case.tier, channel=channel)
        retry = case.recover and stage == 2
        launch = case.launch() if stage == 1 and not approval else None
        self.add("script", "coordinator", dict(batch=f"{stage}-{approval}", roles=["HOST"],
                                                modelConfig=case.launch()["meta"]["modelConfig"]))
        if not launch:
            self.add("tool", "coordinator", SELECTION)
        if baseline:
            if approval:
                body = "已批准实施，请在当前上下文完成 Stage 1 提交与状态更新并验证 READY=1。"
            else:
                self.add("read", "coordinator", old[stage-1])
                body = fill(old[stage-1], case)
        else:
            body = cards.message(contracts.validate("command", cmd), launch)
            # Native sender sees generated text and must copy it into the host calls.
            if launch:
                self.add("read", "coordinator", (HERE.parent / "references/communication.md").read_text())
                brief = case.launch()
                del brief["meta"]["modelConfig"]
                self.add("tool", "coordinator", brief, "out")
            # Observed launch selection for bind, idle child selection for later prepare.
            self.add("tool", "coordinator", SELECTION, "out")
            arguments = dict(clientRequestId=cmd["request"], message=body)
            if launch:
                arguments["modelSelection"] = SELECTION
            else:
                arguments.update(threadId="W1", mode="queue", freshContext=stage > 1)
            if channel == "output":
                arguments["outputSchema"] = contracts.schema("event")
            for _ in range(2 if retry else 1):
                self.add("script", "coordinator", arguments)
                if channel == "output":
                    self.add("schema", "coordinator", arguments["outputSchema"], "out")
        self.bodies[stage] = body
        self.cards["approval" if approval else "B" + str(stage)] += len(body.encode())
        self.send("command", "coordinator", "host", body, retry=retry)
        self.add("tool", "coordinator", dict(runId=cmd["request"], threadId="W1", status="running"))
        if not baseline:
            self.add("script", "coordinator", {"bound": True})
        if stage > 1:
            workflow = case.state(stage)
            if baseline:
                self.add("script", "host", "READY=1\nHEAD=" + cmd["head"])
                self.add("script", "host", workflow)
            else:
                projection = state.project(workflow, f"stage{stage}")
                self.add("script", "host", cards.context_card(cmd, projection))
        if not baseline and (case.direct or stage == 3):
            self.add("read", "host", (HERE.parent / "references/delivery.md").read_text())
        return cmd

    def result(self, cmd):
        stage, case = self.stage, self.case
        pause = case.pause and cmd["op"] == "task.start"
        final = stage == 3 or case.direct
        head = FINAL if final else (BASE if pause else [PLAN, IMPLEMENTED][stage-1])
        pr = None
        if final and case.publish:
            pr = {"url": "https://example.invalid/pr/1", "head": FINAL, "base": "main"}
            self.add("tool", "host", pr)
            if cmd["channel"] != "baseline":
                self.add("tool", "coordinator", dict(pr, branch="feat/demo", remoteHead=FINAL, targetHead=BASE), "out")
        if cmd["channel"] == "baseline":
            summary = ("View.empty PASS, build + lint passed. Retained build output." if final
                       else "Plan ready. Waiting for approval." if pause else "READY=1, state updated.")
            event = f"Stage {stage} {head} {summary}"
        else:
            event = dict(v=1, task=case.name, stage=stage, request=cmd["request"], head=head,
                         event="task.completed" if final else "stage.completed",
                         evidenceRef="delivery" if final else ("plan" if stage == 1 else "calibration"))
            if pause:
                self.add("read", "host", (HERE.parent / "references/incident.md").read_text())
                incident = dict(event="decision.required", summary="实施需要确认",
                                options=["继续", "暂停"], recommendation="继续")
                self.add("tool", "host", incident, "out")
                event.update(incident, evidenceRef="incident")
            self.add("script", "host", contracts.validate("event", event))
        if case.recover and stage == 2:
            self.add("result", "coordinator", "stale run", result="invalid")
        self.send("result", "host", "coordinator", event)
        if cmd["channel"] != "baseline":
            self.add("tool", "coordinator", event, "out")
            action = "delivered" if final else ("hold" if pause else "ready")
            self.add("script", "coordinator", dict(action=action, stage=stage, head=head))
            if final:
                self.add("script", "coordinator", evidence.render(evidence.index(head, case.completed(pr))))

    def replay(self, channel, old, plan, rounds):
        for stage in ([1] if self.case.direct else [1, 2, 3]):
            self.stage = stage
            cmd = self.stage_card(channel, old, False)
            self.roles(channel == "baseline", plan, rounds)
            self.now += 100 * stage
            self.result(cmd)
            if stage == 1 and self.case.pause:
                self.now += 300
                self.result(self.stage_card(channel, old, True))
        self.add("gate", "coordinator", None)
        return dict(summarize(self.rows), generated_bytes=dict(self.cards))


def suite(channel, old, plan, rounds):
    tasks = {case.name: Trace(case).replay(channel, old, plan, rounds) for case in CASES}
    wall = max(case.starts_at + tasks[case.name]["wall_ms"] for case in CASES if case.name.startswith("E"))
    return dict(tasks=tasks, parallel_wall_ms=wall, channel=channel, unit="UTF-8 bytes",
                baseline_revision=REVISION, timing="synthetic", cache="cold", provider_usage="unknown",
                model="demo/high", transport="native", static_templates=[len(x.encode()) for x in old])


def snapshot(report):
    return {name: dict(bytes=r["bytes"], generated=r["generated_bytes"], by_kind=r["by_kind"],
                       max_return=r["max_return_bytes"], gate=r["final_gate"],
                       digest=sha256(compact(r).encode()).hexdigest()) for name, r in report["tasks"].items()}


def run(channel):
    baseline = channel == "baseline"
    return suite(channel, templates() if baseline else [], planning(baseline), review_rounds(baseline))


def compare(old, new):
    print("All rows measure the trial, including small direct A/E2. Positive delta means more traffic.")
    print("case        baseline  candidate  delta    B2+B3 out  reduction   schema  read  script")
    for name, row in snapshot(new).items():
        prior = old[name]
        before, after = prior["bytes"], row["bytes"]
        left, right = [sum(x["generated"].get(key, 0) for key in ("B2", "B3")) for x in (prior, row)]
        ratio = f"{1-right/left:.1%}" if left else "n/a"
        traffic = row["by_kind"]
        print(f"{name:10} {before:9} {after:10} {after-before:7} {right:11} {ratio:>9} "
              f"{traffic.get('schema', 0):8} {traffic.get('read', 0):5} {traffic['script']:7}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["compare", "report", "verify-baseline", "snapshot"])
    parser.add_argument("--channel", choices=["message", "output", "baseline"], default="message")
    args = parser.parse_args()
    if args.channel == "baseline" and args.action != "report":
        parser.error("--channel baseline is for detailed reports")
    baseline = args.action in {"verify-baseline", "snapshot"}
    report = run("baseline" if baseline else args.channel)
    if args.action == "snapshot":
        print(json.dumps(snapshot(report), indent=2, sort_keys=True))
    elif args.action == "report":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        frozen = json.loads((HERE / "baseline.json").read_bytes())
        if baseline:
            if frozen != snapshot(report):
                raise SystemExit("baseline drift")
            print("baseline verified", REVISION)
        else:
            compare(frozen, report)


if __name__ == "__main__":
    main()
