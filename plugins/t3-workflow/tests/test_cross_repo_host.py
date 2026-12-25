"""Binding a Worker from thread pages in the exact form of the T3 host, observed read-only on 2026-12-26."""
import unittest

from cross_repo_support import WORKER, CrossRepoFixture
from retirement import messages


class HostPages(CrossRepoFixture):
    def host_pages(self, items, worktree, **options):
        """The host leaves out `earlierPosition` on the oldest page and lists runs only on the newest one."""
        pages = self.pages(items, worktree, **options)
        for number, page in enumerate(pages):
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

    def test_a_read_from_a_later_position_is_not_whole(self):
        pages = self.host_pages([self.message(self.text, position=5)], self.worktree)
        with self.assertRaisesRegex(ValueError, "invalid earlierPosition"):
            messages.parse(pages, WORKER)


if __name__ == "__main__":
    unittest.main()
