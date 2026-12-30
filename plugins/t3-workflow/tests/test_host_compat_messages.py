"""Message provenance at the commands that act on host text."""
from contextlib import contextmanager
from copy import deepcopy
import json

from cross_repo_support import LEAD_B, SHAPES, WORKER, CrossRepoFixture, ObservedRuns, run_id
from host_compat_support import BAD_HUMAN, read_page
from kerrigan_support import OPTIONS, WORDING
from lead_rotate_support import LeadFixture, call
from peer_inquiry_support import PeerFixture
from retirement_support import LEAD
import test_cross_repo_host
from test_kerrigan_replies import ReplyFixture
from test_kerrigan_requests import RequestFixture
import test_peer_inquiry
from test_retirement_phases import RetirementExecutionFixture


def damage_item(item, fields):
    item.update(fields)
    if fields.get("createdBy", "") is None:
        del item["createdBy"]


@contextmanager
def restore_records(paths):
    snapshot = {path: path.read_bytes() if path.exists() else None for path in paths}
    try:
        yield
    finally:
        for path, contents in snapshot.items():
            if contents is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or path.read_bytes() != contents:
                path.write_bytes(contents)


class HumanQuotes(ReplyFixture, RequestFixture):
    def proof(self, *args, **kwargs):
        quotes, quotes_file, read, path = super().proof(*args, **kwargs)
        page = json.loads(path.read_text())
        page = read_page(page, compact=getattr(self, "compact", False))
        if getattr(self, "damage", None):
            damage_item(page["items"][-1], self.damage)
        return quotes, quotes_file, read, self.file(page)

    def test_compact_messages_carry_reply_request_and_dismiss(self):
        self.start()
        self.coordinator()
        for compact in (False, True):
            for verb in ("reply", "request", "dismiss"):
                with self.subTest(compact=compact, verb=verb):
                    self.compact = compact
                    if verb == "request":
                        result = self.request("ready", *self.read(), text=f"{WORDING} {compact}")
                        message = self.send(result, LEAD_B, "T3_KERRIGAN_REQUEST_V1 ")
                        self.assertIn(WORDING, message)
                    else:
                        label, shown = self.question_item(source=f"{verb}-{compact}")
                        if verb == "reply":
                            _, payload = self.wire(self.order(label, shown))
                            self.assertEqual(payload["quotes"], [OPTIONS[0]])
                        else:
                            proof = self.proof([(4, "human", f"Dismiss {label}")], active=4)
                            result = self.hub("dismissed", "dismiss", *self.hub_args(), "--item", label, *proof)
                            self.assertNotIn("hostCall", result)

    def test_bad_provenance_never_counts_as_human(self):
        self.start()
        label, shown = self.question_item()
        self.compact = True
        for name, change in BAD_HUMAN.items():
            with self.subTest(name=name), self.unchanged():
                self.damage = change
                result = self.order(label, shown, outcome="not_human")
                self.assertNotIn("hostCall", result)


class RetirementConfirmation(RetirementExecutionFixture):
    def consent_evidence(self, compact, damage=None):
        def mutate(request, envelope):
            if request["kind"] == "messages":
                pages = envelope["result"]
                for entry in pages:
                    page = entry.get("page", entry)
                    converted = read_page(page, compact=compact)
                    if "page" in entry:
                        entry["page"] = converted
                    else:
                        entry.update(converted)
                if damage:
                    page = pages[0].get("page", pages[0])
                    damage_item(page["items"][-1], damage)
        return self.evidence(mutate=mutate)

    def test_a_compact_confirmation_is_accepted(self):
        self.unit()
        plan = self.clean()
        self.host.say(plan["code"])
        for compact in (False, True):
            with self.subTest(compact=compact):
                if compact:
                    # One reply answers one showing, so the next one needs the plan again.
                    self.show(plan)
                    self.host.say(plan["code"])
                result = self.confirm(plan, evidence=self.consent_evidence(compact))
                self.assertIs(result.get("confirmed"), True, result)
                self.assertEqual(result["digest"], plan["digest"])

    def test_bad_provenance_never_confirms(self):
        self.unit()
        plan = self.clean()
        self.host.say(plan["code"])
        for name, change in BAD_HUMAN.items():
            with self.subTest(name=name):
                result = self.confirm(plan, evidence=self.consent_evidence(True, change))
                self.assertIs(result.get("confirmed"), False, result)
                self.assertIsNone(result["confirmationId"])
        self.assertEqual(self.retire("status", "--thread", LEAD).get("state"), "none")


class InquiryMessages(PeerFixture):
    opened = test_peer_inquiry.Collecting.opened

    def test_a_compact_inquiry_is_answered_and_collected(self):
        self.target()
        for compact in (False, True):
            with self.subTest(compact=compact, stage="answer"):
                envelope = self.envelope(event=f"answer-{compact}")
                page = read_page(self.host_page(envelope), compact=compact)
                self.answer("fact_required", envelope, page=page)
                result = self.answer("reply", envelope, page=page, status="fact_answered",
                                     extra=("--fact", self.saved({"answer": "JSON", "references": ["format.txt"]})))
                self.assertEqual(result["reply"]["evidence"]["answer"], "JSON")
            with self.subTest(compact=compact, stage="collect"):
                event = f"collect-{compact}"
                envelope, message = self.opened(event=event)
                page = self.host_page(envelope, text=message, state="completed", replies=[self.reply_text(envelope)])
                result = self.collect("fact_answered", page=read_page(page, compact=compact), event=event)
                self.assertEqual(result["reply"]["evidence"]["answer"], "JSON")

    def test_bad_provenance_is_no_inquiry_and_no_answer(self):
        self.target()
        variants = {**BAD_HUMAN, "wrong creation source": {"creationSource": []}}
        for index, (name, change) in enumerate(variants.items()):
            with self.subTest(name=name, stage="answer"):
                envelope = self.envelope(event=f"answer-bad-{index}")
                page = read_page(self.host_page(envelope), compact=True)
                damage_item(page["items"][0], change)
                result = self.invoke(*self.answer_args(envelope, page=page), at=self.other)
                if result.returncode == 0:
                    ignored = self.result(result, "ignore")
                    self.assertIsNone(ignored.get("reply"))
                else:
                    self.result(result, "error")
                    self.assertNotIn("Traceback", result.stderr)
            if name in ("sender", "no author"):
                continue
            with self.subTest(name=name, stage="collect"):
                event = f"collect-bad-{index}"
                envelope, message = self.opened(event=event)
                page = self.host_page(envelope, text=message, state="completed", replies=[self.reply_text(envelope)])
                result = read_page(page, compact=True)
                result["items"][-1].update(change)
                proc = self.invoke("collect", *self.active(), "--event", event, "--run-id", run_id(LEAD_B, 2),
                                   "--read", f"{LEAD_B}={self.saved(result)}")
                if proc.returncode == 0:
                    output = self.result(proc, "unreachable")
                    self.assertIsNone(output["reply"])
                else:
                    self.result(proc, "error")


class LeadAcceptance(LeadFixture):
    def launch_evidence(self, child, compact, damage=None):
        answers = self.host.reads([call("t3_thread_list"),
                                   call("t3_thread_read", threadId=child, afterPosition=-1)], child)
        for answer in answers:
            result = answer["result"]
            if "thread" in result:
                answer["result"] = read_page(result, compact=compact)
                if damage:
                    damage(answer["result"]["items"][0])
        return {"answers": answers}

    def test_a_compact_launch_message_is_accepted(self):
        self.start()
        pending = self.prepare_rotation()
        child = self.launch_rotation(pending)
        for compact in (True, False):
            with self.subTest(compact=compact), restore_records((self.group_path, self.session_path, self.sidecar())):
                body = self.launch_evidence(child, compact)
                result = self.command(*self.accept_args(pending, child, "--no-send", body=body))
                self.outcome(result, "accepted")
                self.assertEqual(self.record()["leadThreadId"], child)

    def test_a_launch_message_without_local_source_is_refused(self):
        self.start()
        pending = self.prepare_rotation()
        child = self.launch_rotation(pending)
        for name, compact, damage in (
            ("foreign", True, lambda item: item.update(sourceThreadId="foreign-thread")),
            ("inherited", True, lambda item: item.update(visibility="inherited")),
            ("cut", False, lambda item: item.update(textTruncated=True)),
            ("full without its source", False, lambda item: item.pop("sourceThreadId")),
        ):
            with self.subTest(name=name):
                before = self.snapshot()
                body = self.launch_evidence(child, compact, damage)
                result = self.command(*self.accept_args(pending, child, "--no-send", body=body))
                self.refused_rotation(result)
                self.assertRegex(result.stderr, r"refused: (thread_foreign|evidence_missing|evidence_invalid)\b")
                self.assertEqual(self.snapshot(), before)


class WorkerBinding(ObservedRuns, CrossRepoFixture):
    host_pages = test_cross_repo_host.HostPages.host_pages

    def setUp(self):
        super().setUp()
        self.gid = self.source()
        _, call_args = self.launched(self.gid)
        self.text = call_args["message"]
        self.worktree = self.linked_worktree(self.other, "worker-host")

    def binding(self, pages):
        return ["remote-state", *self.state_args(self.gid, self.worktree, "--worker-read", self.file(pages))]

    def bound_from(self, pages):
        self.flow("group", *self.binding(pages))
        self.assertEqual(self.group(self.gid)["tasks"]["task-b"]["workerThreadId"], WORKER)

    def compact_chain(self, pages, *, reduce=False):
        return [dict(entry, page=read_page(entry["page"], compact=True, reduced=reduce and index > 0))
                for index, entry in enumerate(pages)]

    def bind_both(self, full, compact):
        for form, pages in (("full", full), ("compact", compact)):
            with self.subTest(form=form), restore_records(self.group_files()):
                self.bound_from(pages)

    def group_files(self):
        return list((self.repo / ".git/t3-project-groups-v1/groups").glob("*.json"))

    def test_a_compact_launch_message_binds_the_worker(self):
        pages = self.host_pages([self.message(self.text)], self.worktree)
        self.bind_both(pages, self.compact_chain(pages))

    def test_a_foreign_launch_message_does_not_bind(self):
        pages = self.host_pages([self.message(self.text)], self.worktree)
        for change in ({"senderThreadId": "different-dispatcher"}, {"visibility": "inherited"},
                       {"sourceThreadId": "foreign-thread"}):
            for compact in (False, True):
                with self.subTest(change=change, compact=compact):
                    chain = self.compact_chain(pages) if compact else deepcopy(pages)
                    chain[0]["page"]["items"][0].update(change)
                    with restore_records(self.group_files()):
                        self.refused(*self.binding(chain))

    def chain(self):
        return self.host_pages([self.message(self.text), self.message("Continue", ordinal=2, position=7)],
                               self.worktree, size=1)

    def test_reduced_older_pages_bind_the_worker(self):
        pages = self.chain()
        self.bind_both(pages, self.compact_chain(pages, reduce=True))

    def test_contradicting_pages_do_not_bind(self):
        for name in ("project", "worktree", "thread", "cursor", "newest"):
            for compact in (False, True):
                with self.subTest(name=name, compact=compact):
                    pages = self.chain()
                    if compact:
                        pages = self.compact_chain(pages, reduce=True)
                    older = pages[1]["page"]["thread"]
                    if name == "project":
                        older["projectId"] = "foreign-project"
                    elif name == "worktree":
                        older["worktreePath"] = "/tmp/foreign"
                    elif name == "thread":
                        older["threadId"] = "foreign-thread"
                    elif name == "cursor":
                        del pages[1]["requestedCursor"]
                    else:
                        pages[0]["page"] = read_page(pages[0]["page"], reduced=True)
                    self.refused(*self.binding(pages))

    def test_cut_messages_that_can_hide_a_marker_block(self):
        marker = self.text.splitlines()[0]
        for text, cut in ((marker, {"textTruncated": True}), (marker[:-1], {"textTruncated": True}),
                          (marker, {"nextTextOffset": None}), (marker, {"nextTextOffset": 7})):
            with self.subTest(cut=cut, text=text):
                message = self.message(text, **cut)
                if "nextTextOffset" in cut:
                    del message["textTruncated"]
                pages = self.host_pages([message], self.worktree)
                self.refused(*self.binding(pages))
        launch = self.message(self.text + "\nCut suffix", textTruncated=True, nextTextOffset=20000)
        later = dict(SHAPES["assistantMessage"], position=7, sourceThreadId=WORKER,
                     text="Partial reply", textTruncated=True)
        pages = self.host_pages([launch, later], self.worktree, size=1)
        self.bound_from(pages)
