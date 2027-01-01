import json
import os
from pathlib import Path

from cleanup_targets_support import LEAD, PROFILES, TARGETS, TASK, WORKER, TargetFixture, profile, strategy_document


class CleanupTargetsChoice(TargetFixture):
    def prompt(self, gid, *tasks, status="prompt"):
        return self.target("prompt", "--workflow", PROFILES[0], "--thread", LEAD, "--group", gid,
                           *(arg for task in (tasks or (TASK,)) for arg in ("--task", task)), status=status)

    def choose(self, prompt, answer, status="sealed", thread=LEAD):
        return self.target("choose", "--prompt", prompt["promptId"], "--thread", thread,
                           "--answer", self.file(answer), status=status)

    def native(self, prompt, *indices, locale="en", **changes):
        options = prompt["labels"][locale]
        return {"channel": "native", "promptId": prompt["promptId"], "threadId": LEAD,
                "question": prompt["text"][locale], "options": options,
                "selected": [options[i] for i in indices], "answered": True, **changes}

    def choice_refusal(self, prompt, answer, *reasons):
        result = self.choose(prompt, answer, status="refused")
        self.assertIn(result["reason"], reasons, result)
        self.assertFalse(list((self.repo / ".git/t3-cleanup-targets-v1/selections").glob("*.json")))

    def test_saved_choice_and_two_native_languages_with_empty_and_remember_only(self):
        gid = self.unit()
        self.member(gid)
        saved = self.saved_choice("worktree", "remoteBranch")
        self.assertEqual(self.prompt(gid, status="saved")["choice"], saved)
        self.assertFalse(list((self.repo / ".git/t3-cleanup-targets-v1/prompts").glob("*.json")))
        for locale, indices in (("en", ()), ("zh", (3,))):
            self.strategy_value(profile("worktree", remember=False))
            prompt = self.prompt(gid)
            self.assertEqual(prompt["prefill"], {"worktree": True, "localBranch": False,
                                                "remoteBranch": False, "remember": False})
            sealed = self.choose(prompt, self.native(prompt, *indices, locale=locale))
            self.assertEqual(sealed["targets"], dict.fromkeys(TARGETS, False))
            self.assertIs(sealed["remember"], bool(indices))
            if indices:
                self.assertEqual(sealed["save"], {"scope": "global", "profile": PROFILES[0], "value": profile(),
                                                  "revision": prompt["destination"]["revision"]})
            else:
                self.assertIsNone(sealed["save"])

    def strategy_value(self, value):
        path = Path(os.environ["XDG_CONFIG_HOME"]) / "t3-workflow/strategy.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(strategy_document(global_layer={PROFILES[0]: value})))

    def test_valid_numbered_reply_spanning_pages_and_selection_replay(self):
        gid = self.unit()
        self.member(gid)
        prompt = self.prompt(gid)
        self.host.reply(LEAD, prompt["text"]["zh"])
        self.host.say("1、3，4")
        answer = {"channel": "numbered", "pages": self.host.pages(LEAD, size=1)}
        selected = self.choose(prompt, answer)
        self.assertEqual(selected["targets"], {"worktree": True, "localBranch": False, "remoteBranch": True})
        self.assertTrue(selected["remember"])
        replay = self.choose(prompt, answer, status="refused")
        self.assertIn(replay["reason"], ("prompt_answered", "answer_used"))

    def test_native_refuses_unanswered_unknown_options_and_other_thread(self):
        gid = self.unit()
        self.member(gid)
        prompt = self.prompt(gid)
        for changes, reason in (({"answered": False}, "answer_missing"),
                                ({"options": ["unknown"] * 4}, "options_mismatch"),
                                ({"selected": ["unknown"]}, "answer_unclear"),
                                ({"threadId": WORKER}, "thread_mismatch")):
            with self.subTest(reason=reason):
                self.choice_refusal(prompt, {**self.native(prompt), **changes}, reason)

    def test_numbered_intervening_question_two_prompts_and_truncated_reply(self):
        """D3: a bare reply never selects an older, interrupted or truncated picker."""
        gid = self.unit()
        self.member(gid)
        self.member(gid, task="second", worker="second-worker")
        for kind in ("question", "two-prompts", "truncated"):
            with self.subTest(kind=kind):
                self.host.say("Show cleanup options")
                first = self.prompt(gid)
                self.host.reply(LEAD, first["text"]["en"])
                if kind == "question":
                    self.host.message(LEAD, "Intervening notification")
                    self.host.reply(LEAD, "Choose?\n1. Another choice")
                elif kind == "two-prompts":
                    second = self.prompt(gid, "second")
                self.host.say("1", textTruncated=kind == "truncated")
                reasons = {"question": ("answer_not_next", "prompt_not_alone"),
                           "two-prompts": ("prompt_superseded",),
                           "truncated": ("answer_cut",)}[kind]
                pages = {"channel": "numbered", "pages": self.host.pages(LEAD)}
                self.choice_refusal(first, pages, *reasons)
                if kind == "two-prompts":
                    self.choice_refusal(second, pages, "prompt_not_shown")

    def test_numbered_refuses_schedule_agent_queued_and_relayed_claim(self):
        """D3: an accepted Kerrigan claim is no direct human picker answer."""
        gid = self.unit()
        self.member(gid)
        for kind in ("schedule", "agent", "queued", "claim"):
            with self.subTest(kind=kind):
                self.host.say("Show cleanup options")
                prompt = self.prompt(gid)
                self.host.reply(LEAD, prompt["text"]["en"])
                if kind == "schedule":
                    self.host.say("1", messageId="scheduled-task-message:fixture")
                elif kind == "agent":
                    self.host.message(LEAD, "1")
                elif kind == "queued":
                    self.host.say("1", queued=True)
                else:
                    from kerrigan_support import HUB
                    from test_kerrigan_replies import ReplyFixture
                    relay = ReplyFixture()
                    try:
                        relay.setUp()
                        relay.start()
                        label, shown = relay.question_item()
                        order = relay.order(label, shown, text="1")
                        forwarded, _ = relay.wire(order)
                        claim = relay.claim_reply(order)
                        self.assertEqual(claim["answer"]["quotes"], ["1"])
                    finally:
                        relay.doCleanups()
                    self.host.message(LEAD, forwarded, senderThreadId=HUB)
                reasons = {"queued": ("answer_queued",), "claim": ("answer_not_human", "answer_unclear")}
                self.choice_refusal(prompt, {"channel": "numbered", "pages": self.host.pages(LEAD)},
                                    *reasons.get(kind, ("answer_not_human",)))
