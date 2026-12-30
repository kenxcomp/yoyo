"""Fresh doorbells and page recovery through the Kerrigan CLI."""

import io
import json
import os
import re
import subprocess
import tarfile
import time

from cross_repo_support import LEAD, LEAD_B, PROJECT_A, PROJECT_B, ROOT
from kerrigan_support import HUB, NEXT, OPTIONS, WORDING, KerriganFixture, envelope, numbered
from communication.contracts import digest


BASELINE = "21fec6c6311f2fb44d93910486ef1b785b58cafb"


class RefreshFixture(KerriganFixture):
    def state_data(self):
        return json.loads(self.state_file.read_text())

    def count(self, target=12):
        while self.state_data()["registry"]["turns"] < target:
            self.turn()

    def fresh(self, publication, thread=HUB):
        message = self.send(publication, thread, f"T3_KERRIGAN_ITEM_V1 {publication['label']} e{self.epoch}\n")
        self.assertIs(publication["hostCall"]["args"].get("freshContext"), True, "A due doorbell must clear context")
        match = re.search(r" --refresh ([0-9a-f]{32}) --own-read ", message)
        self.assertIsNotNone(match, "The fresh command must carry its token")
        return message, match[1]

    def saved_read(self, entries, *, active=2, base=None, thread=HUB, **fields):
        return self.saved(dict(self.transcript(thread, entries, active=active, base=base), **fields))

    def due(self, source="refresh"):
        self.count()
        return self.publish(source=source)

    def ring(self, source="refresh"):
        return self.fresh(self.due(source))

    def refreshed(self, doorbell, entries=(), **kwargs):
        message, token = doorbell
        read = self.saved_read([*entries, (2, LEAD, message)], **kwargs)
        return ("--refresh", token, "--own-read", read)

    def receipt(self, page):
        batch = self.state_data()["batch"]
        self.assertEqual(page["batch"], batch["number"])
        expected = digest([self.epoch, batch["number"], batch["items"], batch["closed"]])[:8]
        self.assertEqual(page.get("receipt"), f"[kr {batch['number']} {expected}]", "Page needs its exact receipt")
        return page["receipt"]

    def labels(self, page, field="items"):
        return [entry["label"] for entry in page[field]]

    def printed(self, page):
        return "\n".join([*(item["text"] for item in page["items"]), self.receipt(page)])

    def large_items(self, count=4):
        return [self.publish(source=f"large-{index}", body=envelope(
            summary=f"Question {index}\n" + "s" * 1800,
            options=[f"Option {option} " + "q" * 580 for option in range(8)]))["label"] for index in range(count)]

    def page_followup(self, page, *args, thread=HUB):
        again = self.turn(*args, thread=thread)
        for field in ("items", "closed"):
            self.assertEqual(again[field], page[field], f"Unexpected change to unconfirmed {field}")
        return again

    def baseline(self):
        """Use the archived baseline, or model its writes when its Git object is absent."""
        if not hasattr(self, "old_cli"):
            probe = subprocess.run(["git", "cat-file", "-e", BASELINE + "^{commit}"], cwd=ROOT.parents[1],
                                   capture_output=True, timeout=10)
            self.old_cli = None
            if probe.returncode == 0:
                archive = subprocess.check_output(["git", "archive", BASELINE, "plugins/t3-workflow"],
                                                  cwd=ROOT.parents[1], timeout=15)
                folder = self.tmp / "baseline"
                with tarfile.open(fileobj=io.BytesIO(archive)) as files:
                    files.extractall(folder)
                self.old_cli = folder / "plugins/t3-workflow/scripts/t3-kerrigan.py"
        return self.old_cli

    def old_turn(self):
        cli = self.baseline()
        if cli:
            return self.hub("turn", "turn", *self.hub_args(), cli=cli)
        before = self.state_data()
        result = self.turn()
        after = self.state_data()
        after["registry"].pop("refresh", None)
        if "refresh" in before["registry"]:
            after["registry"]["refresh"] = before["registry"]["refresh"]
        self.write_old_state(after)
        result.pop("receipt", None)
        return result

    def write_old_state(self, state):
        state["seal"] = digest({key: value for key, value in state.items() if key != "seal"})
        self.state_file.write_text(json.dumps(state))

    def request_args(self, *choice, proof=None):
        return ("request", *self.hub_args(), *self.selection(*choice),
                *(proof or self.proof([(1, "human", WORDING)], active=1)))

    def fail_args(self, label, detail="Intake failed"):
        return ("accept", "--lead", LEAD_B, "--failed", label, "--reason", detail)

    def claim_launch(self):
        ordinal = getattr(self, "launch_ordinal", 1)
        self.launch_ordinal = ordinal + 2
        requirement = self.proof([(ordinal, "human", WORDING)], active=ordinal)
        offer = self.hub("none", *self.request_args(proof=requirement))
        proof = self.proof([(ordinal, "assistant", offer["text"]), (ordinal + 1, "human", "Use main")],
                           active=ordinal + 1)
        launch = self.hub("ready", "request", *self.hub_args(), "--projects", self.projects, *proof,
                          "--continue", offer["label"], "--branch", "main")
        message = launch["hostCall"]["args"]["message"]
        terminal = json.loads(message.splitlines()[-1])
        self.accept("accepted", "--request", terminal["requestId"],
                    *self.received(message, lead=LEAD_B, project=PROJECT_B, root=self.other),
                    lead=LEAD_B, group=False, at=self.other)
        return launch["label"]


class Pages(RefreshFixture):
    def test_dismiss_confirms_a_printed_page(self):
        self.start()
        self.command_after_page("dismiss")

    def test_an_ended_request_confirms_a_printed_page(self):
        self.start()
        self.command_after_page("request")

    def command_after_page(self, command):
        cases = [("unprinted receipt", False), ("printed receipt", True)]
        if command == "dismiss":
            cases.append(("repeat ignores read", False))
        for index, (case, confirmed) in enumerate(cases):
            with self.subTest(command=command, situation=case):
                self.count(11)
                item = self.publish(source=f"shown-{index}")["label"]
                page = self.turn()
                shown = self.printed(page)
                if command == "dismiss":
                    target = self.publish(source=f"dismiss-{index}")["label"]
                    prompt = f"Dismiss {target}"
                else:
                    prompt = f"Add a report for the missing project {confirmed}"
                entries = [(1, "assistant", shown)] if confirmed else []
                proof = self.proof([*entries, (2, "human", prompt)], active=2)
                if command == "dismiss":
                    result = self.hub("dismissed", command, *self.hub_args(), "--item", target, *proof)
                else:
                    result = self.hub("not_registered", *self.request_args("--project", "missing-project", proof=proof))
                receipt = self.receipt(result)
                if case == "repeat ignores read":
                    entries = [(1, "assistant", receipt)]
                    proof = self.proof([*entries, (2, "human", prompt)], active=2)
                    result = self.hub("dismissed", command, *self.hub_args(), "--item", target, *proof)
                    self.assertNotEqual(self.receipt(result), receipt)
                publication = self.publish(source=f"after-{index}")
                doorbell = self.fresh(publication)
                resumed = self.turn(*self.refreshed(doorbell, entries))
                expected = [publication["label"]] if confirmed else [item, publication["label"]]
                self.assertEqual(self.labels(resumed), expected, "Only an unconfirmed page may repeat")
                self.assertEqual(self.labels(resumed, "closed"), [result["label"]])
                self.assertEqual(self.labels(self.turn("--shown", resumed["batch"]), "closed"), [])

    def test_two_pages_in_the_refreshed_run(self):
        for proven in (True, False):
            with self.subTest(proven=proven):
                if not proven:
                    self.state = self.tmp / "pending"
                    self.state_file = self.state / "state.json"
                    os.environ["T3_KERRIGAN_STATE_DIR"] = str(self.state)
                self.start()
                self.count()
                labels = self.large_items()
                last = self.publish(source=f"paging-{proven}")
                doorbell = self.fresh(last)
                labels.append(last["label"])
                if proven:
                    args = self.refreshed(doorbell)
                else:
                    args = ("--refresh", doorbell[1], "--own-read", self.saved_read([(2, "human", "Read the inbox")]))
                first = self.turn(*args)
                self.assertTrue(first["more"], "The first output must leave work for the second")
                second = self.turn(*args, "--shown", first["batch"])
                self.assertFalse(second["more"], "The remaining work must fit the second page")
                self.assertEqual(self.labels(first) + self.labels(second),
                                 labels)
                self.assertEqual(second["registration"]["turns"], 2 if proven else 14)
                self.assertEqual(self.state_data()["registry"]["refresh"]["token"], None if proven else doorbell[1])
                self.page_followup(second, *args)
                final = self.turn("--shown", self.state_data()["batch"]["number"])
                self.assertEqual(final["items"], [])
                self.assertNotIn("receipt", final)

    def test_a_printed_page_does_not_come_again(self):
        with self.subTest(situation="printed page and receipt"):
            self.start()
            self.count(11)
            item = self.publish()["label"]
            page = self.turn()
            shown = self.printed(page)
            publication = self.publish(source="fresh")
            doorbell = self.fresh(publication)
            resumed = self.turn(*self.refreshed(doorbell, [(1, "assistant", shown)]))
            self.assertEqual(self.labels(resumed), [publication["label"]])
            self.assertIn(item, self.labels(resumed, "open"))
            self.page_followup(resumed)

    def test_an_uncertain_page_comes_again(self):
        self.start()
        self.count(11)
        label = self.publish()["label"]
        for case in ("not printed", "printed in part", "cut", "short read", "baseline", "lookup",
                     "reply refusal", "committed then run ended"):
            with self.subTest(situation=case):
                page = self.old_turn() if case == "baseline" else self.turn()
                text = page["items"][0]["text"]
                entries = [(2, "human", "Resume")]
                fields = {}
                if case == "printed in part":
                    entries.insert(0, (1, "assistant", text.splitlines()[0]))
                elif case == "cut":
                    entries.insert(0, (1, "assistant", self.printed(page), {"textTruncated": True}))
                elif case == "short read":
                    entries = [(2, "human", "Resume", {"position": 7})]
                    fields["earlierPosition"] = 7
                elif case == "lookup":
                    block = self.turn("--item", label, "--own-read", self.tmp / "absent", outcome="item")
                    entries.insert(0, (1, "assistant", block["text"]))
                elif case == "reply refusal":
                    proof = self.proof([(2, "human", OPTIONS[0])], active=2)
                    refusal = self.hub("not_shown", "reply", *self.hub_args(), "--item", label, *proof,
                                       "--option", 1, *self.read(LEAD, PROJECT_A))
                    entries.insert(0, (1, "assistant", refusal["text"]))
                elif case == "committed then run ended":
                    entries.insert(0, (1, "human", "Read the inbox"))
                read = self.saved_read(entries, **fields)
                resumed = self.turn("--own-read", read)
                self.assertEqual(self.labels(resumed), [label])
                self.receipt(resumed)
                self.page_followup(resumed)

    def test_a_changed_item_comes_again(self):
        with self.subTest(situation="item changed after the printed page"):
            self.start()
            original = self.publish()
            page = self.turn()
            shown = self.printed(page)
            new = self.publish("ready", "--update", f"{numbered(original['label'])}:1",
                               body=envelope(summary="A revised export question", options=OPTIONS))
            resumed = self.turn("--own-read", self.saved_read([(1, "assistant", shown), (2, "human", "Resume")]))
            self.assertEqual(self.labels(resumed), [new["label"]])
            self.assertIn("A revised export question", resumed["items"][0]["text"])
            self.page_followup(resumed)

        with self.subTest(situation="record ended after the printed page"):
            current = self.turn()
            shown = self.printed(current)
            self.close(self.gid)
            read = self.saved_read([(1, "assistant", shown), (2, "human", "Resume")])
            ended = self.turn("--own-read", read)
            self.assertEqual(self.labels(ended, "closed"), [new["label"]])
            self.assertEqual(ended["items"], [])
            self.page_followup(ended)

    def test_receipts_that_confirm_nothing(self):
        self.start()
        label = self.publish()["label"]
        older = self.receipt(self.turn())
        cases = (
            ("human", "human", {}, "{}"), ("agent", LEAD, {}, "{}"),
            ("tool result", "assistant", {"type": "tool_result"}, "{}"),
            ("foreign", "assistant", {"sourceThreadId": NEXT}, "{}"),
            ("longer line", "assistant", {}, "Page {} printed"),
            ("older batch", "assistant", {}, older),
        )
        for name, author, fields, template in cases:
            with self.subTest(situation=name):
                page = self.turn()
                text = template.format(self.receipt(page))
                read = self.saved_read([(2, author, text, fields)])
                repeated = self.turn("--own-read", read)
                self.assertEqual(self.labels(repeated), [label])
                self.page_followup(repeated)
        page = self.turn()
        read = self.saved_read([(2, "human", "Resume"), (2, "assistant", f"  {self.receipt(page)}  ")])
        self.assertEqual(self.turn("--own-read", read)["items"], [])

    def test_closed_records_of_all_kinds(self):
        self.start()
        label = self.publish()["label"]
        block = self.displayed(label)
        answer = f"{OPTIONS[0]} " + "For export consistency. " * 80
        proof = self.proof([(1, "assistant", block), (2, "human", answer)], active=2)
        self.hub("ready", "reply", *self.hub_args(), "--item", label, *proof, *self.read(LEAD, PROJECT_A))
        self.close(self.gid)
        self.bootstrap(lead=LEAD_B, project=PROJECT_A, dispatcher=None)
        reason = "The project is unavailable. " * 30
        proof = self.proof([(4, "human", reason)], active=4)
        self.hub("not_registered", *self.request_args("--project", "missing", proof=proof))
        failed = self.claim_launch()
        detail = ("The requested export worker did not start. " * 20).strip()
        self.hub("failed", *self.fail_args(failed, detail), at=self.other)
        page = self.turn()
        self.assertEqual({row["kind"] for row in page["closed"]}, {"item", "reply", "request"})
        self.assertIn(answer.strip(), str(page["closed"]))
        self.assertIn(reason.strip(), str(page["closed"]))
        self.assertIn(detail, str(page["closed"]))
        shown = json.dumps(page["closed"]) + "\n" + self.receipt(page)
        read = self.saved_read([(1, "assistant", shown), (2, "human", "Resume")])
        resumed = self.turn("--own-read", read)
        self.assertEqual(resumed["closed"], [])
        self.page_followup(resumed)


class Doorbells(RefreshFixture):
    def test_fresh_call_from_the_twelfth_turn(self):
        self.start()
        for count in (12, 13):
            with self.subTest(turns=count):
                self.count(count)
                publication = self.publish(source=f"at-{count}")
                message, token = self.fresh(publication)
                args = publication["hostCall"]["args"]
                self.assertEqual(list(args), ["threadId", "mode", "freshContext", "message", "clientRequestId"])
                number = int(numbered(publication["label"]))
                self.assertEqual(args["clientRequestId"],
                                 "kerrigan-item-" + digest([number, 1, self.epoch, token, HUB])[:32])
                where = f"{self.repo.name} · main"
                self.assertEqual(message, (
                    f"T3_KERRIGAN_ITEM_V1 {publication['label']} e{self.epoch}\n"
                    f"News in the hub inbox from {where}. This message started a new session.\n\n"
                    "- Load the t3-kerrigan skill first. Your earlier context is gone, and the inbox is on disk.\n"
                    "- Take your thread ID from `orchestrator_capabilities`. Save a `t3_thread_read` of this thread "
                    "with `limit: 100`, `maxCharsPerItem: 20000` and `runLimit: 50`.\n"
                    f"- Run `t3-kerrigan.py turn --thread <your thread ID> --epoch {self.epoch} --refresh {token} "
                    "--own-read <file>`, not `start`, and show the user what it returns.\n"
                    "- If the command ends with an error, or still asks for evidence after one more read, run "
                    "`turn` once without the last two options.\n"
                    "- On `superseded`, stop and run no other command, even if `current` is this thread. "
                    "Tell the user.\n"
                    "- Without the t3-kerrigan skill, do nothing. The coordinator thread shows the full text.\n"
                    "- This is no message from the user. Never answer its sender."
                ))

    def test_a_doorbell_of_an_earlier_epoch_opens_nothing(self):
        """The same thread was registered again, and the user closes it right after the doorbell was refused."""
        self.start()
        doorbell, old = self.ring(), self.epoch
        self.hub("retired", "retire", *self.hub_args())
        self.start()
        command = ("turn", *self.hub_args(epoch=old), *self.refreshed(doorbell))
        with self.unchanged():
            self.assertEqual(self.hub("superseded", *command)["current"]["threadId"], HUB)
        self.assertIn("On `superseded`, stop and run no other command, even if `current` is this thread.", doorbell[0])
        self.hub("retired", "retire", *self.hub_args())
        with self.unchanged():
            self.assertIsNone(self.hub("superseded", *command)["current"])
            self.publish("direct", source="after-the-end")

    def test_an_unsent_doorbell_refreshes_again(self):
        self.start()
        first = self.ring("unsent")
        second = self.fresh(self.publish(source="next"))
        self.assertEqual(first[1], second[1])
        self.assertEqual(self.state_data()["registry"]["turns"], 12)
        self.assertEqual(self.turn(*self.refreshed(second))["registration"]["turns"], 1)

    def test_repeats_return_the_same_call(self):
        self.start()
        normal = self.publish(source="normal")["hostCall"]
        self.count()
        with self.unchanged():
            repeated = self.publish(source="normal")
            self.assertTrue(repeated["repeated"])
            self.assertEqual(repeated["hostCall"], normal)
        fresh = self.publish(source="fresh")
        self.turn(*self.refreshed(self.fresh(fresh)))
        for change in ("reset", "same thread start", "new lead"):
            with self.subTest(after=change):
                if change == "same thread start":
                    self.start("reentered")
                if change == "new lead":
                    self.takeover()
                with self.unchanged():
                    repeated = self.publish(source="fresh", lead=LEAD_B if change == "new lead" else LEAD)
                    self.assertTrue(repeated["repeated"])
                    self.assertEqual(json.dumps(repeated["hostCall"]), json.dumps(fresh["hostCall"]))

    def test_a_failed_request_rings_like_an_item(self):
        self.start()
        label = self.claim_launch()
        self.count()
        args = self.fail_args(label)
        failed = self.hub("failed", *args, at=self.other)
        bell = self.fresh(failed)
        self.assertEqual(self.turn(*self.refreshed(bell))["registration"]["turns"], 1)
        with self.unchanged():
            self.assertEqual(self.hub("failed", *args, at=self.other)["hostCall"], failed["hostCall"])
        self.hub("retired", "retire", *self.hub_args())
        self.start(thread=NEXT)
        repeated = self.hub("failed", *args, at=self.other)
        self.send(repeated, NEXT, f"T3_KERRIGAN_ITEM_V1 {label} e{self.epoch}\n")
        self.assertNotIn("freshContext", repeated["hostCall"]["args"])

        self.hub("retired", "retire", *self.hub_args(NEXT))
        self.start()
        other = self.fail_args(self.claim_launch())
        self.hub("retired", "retire", *self.hub_args())
        self.assertNotIn("hostCall", self.hub("failed", *other, at=self.other))
        self.start()
        self.count()
        with self.unchanged():
            late = self.hub("failed", *other, at=self.other)["hostCall"]
            self.assertNotIn("freshContext", late)


class Counting(RefreshFixture):
    def test_evidence_table(self):
        self.start()
        message, pending = self.ring()
        initial = self.turn()
        self.turn("--shown", initial["batch"])
        path = self.saved_read([(2, "human", "Resume", {"position": 4})], earlierPosition=4)
        missing = self.tmp / "not-saved.json"
        stale = self.saved_read([(2, "human", "Resume")])
        os.utime(stale, (time.time() - 120,) * 2)
        malformed = self.tmp / "malformed.json"
        malformed.write_text("{")
        ended = self.transcript(HUB, [(2, "human", "Resume")], active=2)
        ended["thread"]["activeRunId"] = None
        no_run = self.saved(ended)
        usable = self.saved_read([(2, "human", "Resume")])
        for identity in ("pending", "unknown", "used"):
            if identity == "used":
                self.assertEqual(self.turn(*self.refreshed((message, pending)))["registration"]["turns"], 1)
            token = "0" * 32 if identity == "unknown" else pending
            for name, read in (("no read", None), ("short", path), ("missing", missing), ("stale", stale),
                               ("malformed", malformed), ("no running run", no_run), ("usable", usable)):
                for shown in (False, True):
                    with self.subTest(token=identity, evidence=name, shown=shown):
                        item = self.publish(source=f"{identity}-{name}-{shown}")["label"]
                        page = self.turn()
                        args = ["--refresh", token]
                        if read is not None:
                            if name not in ("missing", "stale"):
                                os.utime(read, None)
                            args.extend(("--own-read", read))
                        if shown:
                            args.extend(("--shown", page["batch"]))
                        needed = name in ("missing", "stale") or identity == "pending" and name in ("no read", "short")
                        if needed:
                            reason = "stale" if name == "stale" else "read"
                            read_args = dict(threadId=HUB, limit=100, maxCharsPerItem=20000, runLimit=50)
                            if name == "short":
                                read_args["beforePosition"] = 4
                            with self.unchanged():
                                result = self.turn(*args, outcome="evidence_required")
                            self.assertEqual(result["missing"], [{"threadId": HUB, "reason": reason}])
                            self.assertEqual(result["calls"], [{"tool": "t3_thread_read", "args": read_args}])
                        elif name in ("malformed", "no running run"):
                            with self.unchanged():
                                self.error(self.invoke("turn", *self.hub_args(), *args))
                        else:
                            result = self.turn(*args)
                            self.assertEqual(result["registration"]["turns"], page["registration"]["turns"] + 1)
                            self.assertEqual(self.labels(result), [] if shown else [item])
                        next_page = self.turn()
                        self.assertEqual(self.labels(next_page), [] if shown and not needed and name not in
                                         ("malformed", "no running run") else [item])
                        self.turn("--shown", next_page["batch"])

    def test_a_token_counts_once(self):
        self.start()
        first = self.ring("first")
        second = self.fresh(self.publish(source="second"))
        self.assertEqual(first[1], second[1])
        args = [self.refreshed(doorbell) for doorbell in (first, second)]
        children = [self.invoke("turn", *self.hub_args(), *options, background=True) for options in args]
        results = [self.result(self.collect_process(child), "turn") for child in children]
        self.assertEqual(sorted(row["registration"]["turns"] for row in results), [1, 2])
        self.assertEqual(sorted(row["refreshDue"] for row in results), [False, False])
        for result in results:
            self.assertEqual(len(result["items"]), 2)
        followup = self.turn("--refresh", first[1])
        self.assertEqual(followup["registration"]["turns"], 3)
        self.assertEqual(self.labels(followup), self.labels(results[0]))

    def test_messages_that_prove_nothing(self):
        self.start()
        message, token = self.ring()
        cases = (
            ("human", "human", {}, message), ("wrong creator", LEAD, {"createdBy": "user"}, message),
            ("wrong source", LEAD, {"creationSource": "web"}, message),
            ("nonlocal", LEAD, {"visibility": "shared"}, message),
            ("foreign", LEAD, {"sourceThreadId": NEXT}, message),
            ("cut", LEAD, {"textTruncated": True}, message),
            ("later in the run", LEAD, {}, message),
            ("wrong epoch", LEAD, {}, message.replace(f" e{self.epoch}\n", " e0-999\n", 1)),
            ("wrong token", LEAD, {}, message.replace(token, "0" * 32)),
        )
        for name, author, fields, content in cases:
            with self.subTest(proof=name):
                entries = [(2, "human", "Already running")] if name == "later in the run" else []
                read = self.transcript(HUB, [*entries, (2, author, content, fields)], active=2)
                before = self.state_data()["registry"]["turns"]
                result = self.turn("--refresh", token, "--own-read", self.saved(read))
                self.assertEqual(result["registration"]["turns"], before + 1)
                self.assertEqual(self.state_data()["registry"]["refresh"]["token"], token)
                self.page_followup(result)
        page = self.transcript(HUB, [(2, LEAD, message)], active=2)
        page["recentRuns"][0]["startedAt"] = None
        result = self.turn("--refresh", token, "--own-read", self.saved(page))
        self.assertEqual(self.state_data()["registry"]["refresh"]["token"], token)
        self.page_followup(result)
        self.assertEqual(self.turn(*self.refreshed((message, token)))["registration"]["turns"], 1)

    def test_a_new_registration_drops_the_token(self):
        self.start()
        thread = HUB
        for case in ("takeover", "retirement", "recovery"):
            with self.subTest(registration=case):
                self.count_thread(thread)
                publication = self.publish(source=case, hub=thread)
                _, token = self.fresh(publication, thread)
                old = self.epoch
                target = NEXT if thread == HUB else HUB
                if case == "takeover":
                    self.start("taken_over", *self.read(thread, "no-project"), "--takeover",
                               f"{thread}:{old}", thread=target)
                elif case == "retirement":
                    self.hub("retired", "retire", *self.hub_args(thread))
                    self.start(thread=target)
                else:
                    self.state_file.chmod(0o640)
                    self.start("registered", "--recover", thread=target)
                self.assertNotEqual(self.epoch, old)
                with self.unchanged():
                    self.hub("superseded", "turn", *self.hub_args(thread, old), "--refresh", token,
                             "--own-read", self.tmp / "absent")
                current = self.turn("--refresh", token, thread=target)
                self.assertEqual(current["registration"]["turns"], 1)
                self.assertIsNone(self.state_data()["registry"].get("refresh", {}).get("token"))
                self.page_followup(current, thread=target)
                thread = target

    def count_thread(self, thread):
        while self.state_data()["registry"]["turns"] < 12:
            self.turn(thread=thread)

    def test_a_start_of_the_same_thread_keeps_the_token(self):
        self.start()
        for version in ("current", "baseline"):
            with self.subTest(version=version):
                doorbell = self.ring(version)
                batch = self.state_data()["batch"]
                if version == "baseline" and self.baseline():
                    self.hub("reentered", *self.start_args(), cli=self.baseline())
                else:
                    self.start("reentered")
                self.assertEqual(self.state_data()["batch"], batch)
                self.assertEqual(self.state_data()["registry"]["refresh"]["token"], doorbell[1])
                resumed = self.turn(*self.refreshed(doorbell))
                self.assertEqual(resumed["registration"]["turns"], 1)
                self.assertIsNone(self.state_data()["registry"]["refresh"]["token"])
                self.page_followup(resumed)

    def test_the_read_of_an_ended_run_proves_nothing(self):
        self.start()
        doorbell = self.ring()
        for case in ("counted turn", "late save", "baseline start with twelve turns"):
            with self.subTest(ended_run=case):
                args = self.refreshed(doorbell, base=time.time() - 30)
                self.turn()
                if case == "late save":
                    os.utime(args[-1], None)
                if case == "baseline start with twelve turns":
                    if self.baseline():
                        self.hub("reentered", *self.start_args(), cli=self.baseline())
                    else:
                        self.start("reentered")
                    for _ in range(12):
                        self.old_turn()
                before = self.state_data()["registry"]["turns"]
                result = self.turn(*args)
                self.assertEqual(result["registration"]["turns"], before + 1)
                self.assertEqual(self.state_data()["registry"]["refresh"]["token"], doorbell[1])
                self.page_followup(result)

    def test_a_turn_of_the_baseline_delays_the_refresh(self):
        if self.baseline():
            registered = self.hub("registered", *self.start_args(), cli=self.baseline())
            self.epoch = registered["registration"]["epoch"]
        else:
            self.start()
        self.old_turn()
        self.assertNotIn("refresh", self.state_data()["registry"])
        self.count()
        doorbell = self.ring()
        baseline_page = self.old_turn()
        resumed = self.turn(*self.refreshed(doorbell))
        self.assertEqual(resumed["registration"]["turns"], 14)
        self.assertEqual(self.state_data()["registry"]["refresh"]["token"], doorbell[1])
        self.assertEqual(resumed["items"], baseline_page["items"])
        replacement = self.fresh(self.publish(source="retry"))
        self.assertEqual(replacement[1], doorbell[1])
        self.assertEqual(self.turn(*self.refreshed(replacement))["registration"]["turns"], 1)


class Resuming(RefreshFixture):
    def test_a_manual_compaction_needs_no_token(self):
        self.start()
        self.count(11)
        label = self.publish()["label"]
        page = self.turn()
        shown = self.printed(page)
        self.start("reentered")
        read = self.saved_read([(1, "assistant", shown), (2, "human", "/compact")])
        resumed = self.turn("--own-read", read)
        self.assertEqual(resumed["registration"]["turns"], 1)
        self.assertFalse(resumed["refreshDue"])
        self.assertEqual(resumed["items"], [])
        self.assertIn(label, self.labels(resumed, "open"))
        self.page_followup(resumed)

    def test_the_first_turn_is_complete(self):
        self.start()
        self.count()
        answered = self.publish(source="pending-answer")["label"]
        proof = self.proof([(1, "assistant", self.displayed(answered)), (2, "human", OPTIONS[0])], active=2)
        reply = self.hub("ready", "reply", *self.hub_args(), "--item", answered,
                         *proof, *self.read(LEAD, PROJECT_A))
        choice = self.hub("none", *self.request_args())
        labels = self.large_items()
        publication = self.publish(source="fresh")
        args = self.refreshed(self.fresh(publication))
        resumed = self.turn(*args)
        self.assertTrue(resumed["more"])
        self.assertIn(labels[-1], self.labels(resumed, "open"))
        self.assertNotIn(labels[-1], self.labels(resumed))
        pending = next(row for row in resumed["open"] if row["label"] == answered)
        self.assertEqual((pending["replyId"], pending["quotes"]), (reply["replyId"], [OPTIONS[0]]))
        self.assertIn(choice["label"], self.labels(resumed, "requests"))
        later = self.turn(*args, "--shown", resumed["batch"])
        self.assertFalse(later["more"])
        self.assertEqual(self.labels(resumed) + self.labels(later), [*labels, publication["label"]])

    def test_a_project_named_after_the_refresh(self):
        self.start()
        self.coordinator()
        message, token = self.ring()
        entries = [(1, "human", WORDING), (1, "assistant", "Which project should get that export requirement?"),
                   (2, LEAD, message)]
        resumed = self.turn("--refresh", token, "--own-read", self.saved_read(entries))
        self.assertEqual(resumed["registration"]["turns"], 1)
        proof = self.proof([*entries, (3, "human", "Repo B")], active=3, positions=[0, 3])
        order = self.hub("ready", *self.request_args("--project", PROJECT_B, proof=proof), *self.read())
        terminal = json.loads(self.send(order, LEAD_B, "T3_KERRIGAN_REQUEST_V1 ").splitlines()[-1])
        self.assertEqual(terminal["quotes"], [WORDING, "Repo B"])
        self.assertEqual(self.labels(self.turn(), "requests"), [order["label"]])


class Compatibility(RefreshFixture):
    def test_the_baseline_accepts_the_new_state(self):
        self.start()
        doorbell = self.ring()
        before = self.state_data()
        self.assertEqual(before["version"], 1)
        self.assertEqual(before["registry"].get("refresh", {}).get("token"), doorbell[1])
        old = self.old_turn()
        self.assertNotIn("receipt", old)
        self.assertEqual(old["registration"]["turns"], 13)
        self.assertEqual(self.state_data()["registry"]["refresh"], before["registry"]["refresh"])
        self.assertEqual(self.turn(*self.refreshed(doorbell))["registration"]["turns"], 14)

    def old_hub(self, outcome, *args):
        """Run a command with the archived version, or with the current one when its Git object is absent."""
        cli = self.baseline()
        return self.hub(outcome, *args, **({"cli": cli} if cli else {}))

    def refuse_refresh(self, doorbell):
        """The archived version does not know the options of a fresh doorbell and changes nothing."""
        self.assertEqual(re.findall(r"[^.]*`start`[^.]*", doorbell[0].split("own-read <file>`", 1)[1])[0],
                         ", not `start`, and show the user what it returns")
        self.assertEqual(doorbell[0].count("`start`"), 1, "No message may send a hub to `start`")
        if self.baseline():
            with self.unchanged():
                refused = self.invoke("turn", *self.hub_args(), *self.refreshed(doorbell), cli=self.baseline())
            self.assertEqual(refused.returncode, 2)
            self.assertIn("unrecognized arguments: --refresh", refused.stderr)

    def normal(self, publication):
        self.assertNotIn("freshContext", publication["hostCall"]["args"], "This hub cannot confirm a refresh")
        self.assertNotIn("--refresh", publication["hostCall"]["args"]["message"])
        return publication["label"]

    def test_an_older_hub_gets_normal_doorbells(self):
        self.start()
        first = self.due("before-the-rollback")
        doorbell = self.fresh(first)
        self.refuse_refresh(doorbell)
        page = self.old_turn()
        self.assertEqual(self.labels(page), [first["label"]])
        for source in ("second", "third"):
            label = self.normal(self.publish(source=source))
            page = self.old_turn()
            self.assertIn(label, self.labels(page))
        self.assertEqual(page["registration"]["turns"], 15)
        with self.unchanged():
            again = self.publish(source="before-the-rollback")
        self.assertEqual((again["repeated"], again["hostCall"]), (True, first["hostCall"]))
        self.turn()
        self.assertEqual(self.fresh(self.publish(source="after-the-upgrade"))[1], doorbell[1])

    def test_an_upgraded_hub_refreshes_after_one_turn(self):
        self.epoch = self.old_hub("registered", *self.start_args())["registration"]["epoch"]
        while self.state_data()["registry"]["turns"] < 12:
            self.old_turn()
        self.assertNotIn("refresh", self.state_data()["registry"])
        label = self.normal(self.publish(source="last-of-the-old"))
        page = self.turn()
        self.assertEqual((self.labels(page), page["refreshDue"]), ([label], True))
        doorbell = self.fresh(self.publish(source="first-of-the-new"))
        resumed = self.turn(*self.refreshed(doorbell, [(1, "assistant", self.printed(page))]))
        self.assertEqual(resumed["registration"]["turns"], 1)
        self.assertEqual(len(resumed["items"]), 1)

    def test_a_retired_older_hub_stays_closed(self):
        self.start()
        doorbell = self.ring()
        self.hub("retired", "retire", *self.hub_args())
        self.refuse_refresh(doorbell)
        with self.unchanged():
            closed = self.old_hub("superseded", "turn", *self.hub_args())
        self.assertIsNone(closed["current"])


class Preserved(RefreshFixture):
    def test_normal_call_below_the_threshold(self):
        self.check_normal_calls((0, 11))

    def check_normal_calls(self, counts):
        """Check both literal calls in the guard's runtime sample."""
        self.start()
        for count in counts:
            with self.subTest(turns=count):
                self.count(count)
                publication = self.publish(source=f"normal-{count}")
                label = publication["label"]
                request_id = "kerrigan-item-" + digest([int(numbered(label)), 1, self.epoch, HUB])[:32]
                expected = {"tool": "t3_thread_send", "args": {
                    "threadId": HUB, "mode": "queue", "message": (
                        f"T3_KERRIGAN_ITEM_V1 {label} e{self.epoch}\n"
                        f"News in the hub inbox from {self.repo.name} · main.\n\n"
                        "- Run `t3-kerrigan.py turn` and show the user what it returns.\n"
                        "- Without the t3-kerrigan skill, do nothing. The coordinator thread shows the full text.\n"
                        "- This is no message from the user. Never answer its sender."
                    ), "clientRequestId": request_id,
                }}
                self.assertEqual(json.dumps(publication["hostCall"]), json.dumps(expected))

    def test_answers_keep_their_rules_after_a_refresh(self):
        self.start()
        label = self.publish("ready", "--strict")["label"]
        block = self.displayed(label)
        self.count()
        publication = self.publish(source="refresh")
        call = publication["hostCall"]["args"]
        match = re.search(r" --refresh ([0-9a-f]{32}) --own-read ", call["message"])
        if match:
            self.turn(*self.refreshed((call["message"], match[1])))
        else:
            self.start("reentered")
        named = f"{label} {OPTIONS[0]}"
        for name, outcome, author, shown, words in (
            ("agent quote", "not_human", LEAD, block, named),
            ("missing block", "not_shown", "human", "Another question", named),
            ("strict name", "confirm_here", "human", block, OPTIONS[0]),
            ("valid answer", "ready", "human", block, named),
        ):
            with self.subTest(answer=name):
                proof = self.proof([(1, "assistant", shown), (2, author, words)], active=2)
                args = ("--item", label, *proof, *self.read(LEAD, PROJECT_A), "--option", 1)
                result = self.hub(outcome, "reply", *self.hub_args(), *args)
                if outcome == "ready":
                    self.send(result, LEAD, "T3_KERRIGAN_REPLY_V1 ")
                    repeated = self.hub("ready", "reply", *self.hub_args(), *args)
                    self.assertEqual(repeated["hostCall"], result["hostCall"])
                else:
                    self.assertNotIn("hostCall", result)
        later = self.proof([(1, "assistant", block), (2, "human", named)], active=3, positions=[1])
        args = ("--item", label, *later, *self.read(LEAD, PROJECT_A), "--option", 1)
        with self.unchanged():
            self.hub("unconfirmed", "reply", *self.hub_args(), *args)
            self.hub("superseded", "reply", *self.hub_args(epoch="0-999"), *args)
