"""Facts of the T3 host observed on 2026-12-26: the form of thread pages, and how long a request ID is unique."""
from copy import deepcopy
import unittest

from cross_repo_support import DISPATCHER, SHAPES, WORKER, CrossRepoFixture, ObservedRuns
from retirement import messages

OLD = "2026-12-26T00:00:00Z"


class HostPages(ObservedRuns, CrossRepoFixture):
    def host_pages(self, items, worktree, **options):
        """The host leaves out `earlierPosition` on the oldest page and lists runs only on the newest one."""
        pages = self.pages(items, worktree, **options)
        for number, page in enumerate(item["page"] for item in pages):
            if page["earlierPosition"] is None:
                del page["earlierPosition"]
            if number:
                page["recentRuns"] = []
        return pages

    def setUp(self):
        super().setUp()
        self.gid = self.source()
        self.launch, call = self.launched(self.gid)
        self.text = call["message"]
        self.worktree = self.linked_worktree(self.other, "worker-host")

    def bind_args(self, items, **options):
        pages = self.host_pages(items, self.worktree, **options)
        return ["remote-state", *self.state_args(self.gid, self.worktree, "--worker-read", self.file(pages))]

    def test_binds_one_page_and_completes(self):
        self.flow("group", *self.bind_args([self.message(self.text)]))
        self.assertEqual(self.finish(self.gid, self.launch)["command"]["status"], "completed")

    def test_binds_a_page_chain_with_an_attribution_line(self):
        items = [self.message("Sent by another thread\n" + self.text),
                 self.message("Continue.", ordinal=2, position=7)]
        self.flow("group", *self.bind_args(items, size=1))
        self.assertEqual(self.group(self.gid)["tasks"]["task-b"]["workerThreadId"], WORKER)

    def test_refuses_a_quoted_or_later_marker(self):
        marker = self.text.split("\n", 1)[0]
        for items in ([self.message(f"The log shows {marker} here.")],
                      [self.message("Hello"), self.message(self.text, ordinal=2, position=7)]):
            with self.subTest(items=len(items)):
                self.refused(*self.bind_args(items))

    def test_an_old_send_intent_gives_no_launch_call(self):
        # T3 forgets a request ID when the provider session of the caller ends, so a later repeat starts a second thread.
        self.edit(self.gid, lambda g: g["commands"][self.launch].update(sendIntentAt=OLD))
        result = self.worker("worker-launch", self.gid, self.launch)
        self.assertEqual(result, {"outcome": "reconcile_required", "sendIntentBy": DISPATCHER})

    def test_an_old_send_intent_gives_no_message_call(self):
        self.flow("group", *self.bind_args([self.message(self.text)]))
        self.finish(self.gid, self.launch)
        self.submit_command(self.gid, "task.steer", "steer", summary="Keep the schema.")
        self.claimed(self.gid, "steer")
        self.intent(self.gid, "steer")
        self.assertEqual(self.worker("worker-send", self.gid, "steer")["outcome"], "ready")
        self.edit(self.gid, lambda g: g["commands"]["steer"].update(sendIntentAt=OLD))
        result = self.worker("worker-send", self.gid, "steer")
        self.assertEqual(result, {"outcome": "reconcile_required", "sendIntentBy": DISPATCHER})

    def test_long_texts_do_not_keep_a_task_open(self):
        """The host cuts every text after 20000 characters, and no other read of the message pages shows the rest."""
        launch = self.message(self.text + "\n" + "x" * 20000)
        launch.update(text=launch["text"][:20000], textTruncated=True)
        reply = {**deepcopy(SHAPES["assistantMessage"]), "position": 1, "text": "y" * 20000, "textTruncated": True}
        self.flow("group", *self.bind_args([launch, reply], size=1))
        self.finish(self.gid, self.launch)
        for number, status in ((2, "completed"), (3, "failed")):
            command = f"steer-{number}"
            self.submit_command(self.gid, "task.steer", command, summary="Keep the schema.")
            self.claimed(self.gid, command)
            self.intent(self.gid, command)
            sent = self.worker("worker-send", self.gid, command)["hostCall"]["args"]["message"]
            pages = self.host_pages([launch, reply, self.message(sent, ordinal=number, position=5)], self.worktree,
                                    runs={number: status}, size=1)
            result = ["--status", "rejected", "--error", "run_ended: failed"] if status == "failed" else []
            self.finish(self.gid, command, *result, "--worker-read", self.file(pages))
        self.settle_command(self.gid, self.worktree)
        self.flow("group", *self.freeze_args(self.gid, self.worktree))
        self.assertIsNotNone(self.group(self.gid)["tasks"]["task-b"]["cleanupIntent"])

    def test_a_read_from_a_later_position_is_not_whole(self):
        pages = self.host_pages([self.message(self.text, position=5)], self.worktree)
        with self.assertRaisesRegex(ValueError, "invalid earlierPosition"):
            messages.parse([item["page"] for item in pages], WORKER)


if __name__ == "__main__":
    unittest.main()
