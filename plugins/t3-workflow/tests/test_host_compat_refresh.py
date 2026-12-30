"""The Kerrigan messages between agents in the compact host form: refresh, receipt and order."""
import json

from cross_repo_support import LEAD
from host_compat_support import read_page
from test_kerrigan_refresh import RefreshFixture
from test_kerrigan_replies import ReplyFixture

BAD_SOURCE = {
    "inherited": {"visibility": "inherited"}, "foreign": {"sourceThreadId": "foreign-thread"},
    "visibility type": {"visibility": []}, "source type": {"sourceThreadId": 1},
    "message type": {"messageId": 1}, "sender type": {"senderThreadId": 1},
}
CUT = {"cut": {"textTruncated": True}, "cut flag type": {"textTruncated": "false"}, "offset": {"nextTextOffset": 9}}


class CompactRefresh(RefreshFixture):
    def read_file(self, entries, *, compact, change=None):
        """The saved read of the hub in the running run 2. `change` alters its last item after the conversion."""
        page = json.loads(self.saved_read(entries).read_text())
        page = read_page(page, compact=compact)
        page["items"][-1].update(change or {})
        return self.saved(page)

    def test_a_compact_doorbell_and_receipt_prove_the_refresh(self):
        self.start()
        for compact in (False, True):
            with self.subTest(compact=compact):
                self.count(11)
                shown = self.publish(source=f"shown-{compact}")["label"]
                printed = self.printed(self.turn())
                publication = self.publish(source=f"bell-{compact}")
                message, token = self.fresh(publication)
                read = self.read_file([(1, "assistant", printed), (2, LEAD, message)], compact=compact)
                resumed = self.turn("--refresh", token, "--own-read", read)
                self.assertEqual(resumed["registration"]["turns"], 1, "The doorbell proves the new session")
                self.assertEqual(self.labels(resumed), [publication["label"]], "The printed page is confirmed")
                self.assertIn(shown, self.labels(resumed, "open"))
                self.turn("--shown", resumed["batch"])

    def test_a_compact_doorbell_of_unproven_source_refreshes_nothing(self):
        self.start()
        message, token = self.ring()
        for name, change in {**BAD_SOURCE, **CUT, "human": {"createdBy": "user", "creationSource": "web"}}.items():
            with self.subTest(name=name):
                before = self.state_data()["registry"]["turns"]
                read = self.read_file([(2, LEAD, message)], compact=True, change=change)
                result = self.turn("--refresh", token, "--own-read", read)
                self.assertEqual(result["registration"]["turns"], before + 1)
                self.assertEqual(self.state_data()["registry"]["refresh"]["token"], token)

    def test_a_compact_receipt_of_unproven_source_confirms_nothing(self):
        self.start()
        label = self.publish()["label"]
        for name, change in BAD_SOURCE.items():
            with self.subTest(name=name):
                receipt = self.receipt(self.turn())
                read = self.read_file([(2, "human", "Resume"), (2, "assistant", receipt)], compact=True, change=change)
                self.assertEqual(self.labels(self.turn("--own-read", read)), [label])


class CompactOrder(ReplyFixture):
    damage = None

    def received(self, *args, **kwargs):
        option, path = super().received(*args, **kwargs)
        page = read_page(json.loads(path.read_text()), compact=True)
        page["items"][0].update(self.damage or {})
        return option, self.file(page)

    def test_only_an_order_of_a_proven_source_is_accepted(self):
        self.start()
        label, shown = self.question_item()
        order = self.order(label, shown)
        for name, change in BAD_SOURCE.items():
            with self.subTest(name=name), self.unchanged():
                self.damage = change
                self.claim_reply(order, "foreign_sender")
        self.damage = None
        self.assertEqual(self.claim_reply(order)["label"], label)
