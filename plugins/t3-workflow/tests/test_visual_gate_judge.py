from copy import deepcopy
import json
from pathlib import Path

from visual_gate_support import CELLS, PLAN, VisualFixture, digest, judge_reply


class Capturing(VisualFixture):
    def setUp(self):
        super().setUp()
        self.standalone()
        self.install_contract()

    def test_matrix_sizes_and_scales(self):
        good = self.images()
        mixed = [good[0], self.images(scale=2)[1]]
        unknown = [good[0], dict(good[1], cell="100x100/expanded/light")]
        for items, reason in [(good[:1], "cell_missing"), (good + unknown[1:], "cell_unknown"),
                              (mixed, "image_size"),
                              ([good[0], dict(good[1], chromeComplete=False)], "not_settled"),
                              ([dict(good[0], settledBy="  "), good[1]], "not_settled")]:
            with self.subTest(reason=reason, items=items):
                self.capture(items, reason=reason)
        for scale, jpeg in [(1, False), (2, True), (3, False)]:
            with self.subTest(scale=scale, jpeg=jpeg):
                self.capture(self.images(scale=scale, jpeg=jpeg))
                self.assertEqual({item["scale"] for item in self.section()["captures"]["items"]}, {scale})
        self.capture(self.images(scale=4), reason="image_size")

    def test_unsafe_and_repeated_images(self):
        first, second = self.images()
        original = Path(first["path"])
        link = original.with_name("link.png")
        link.symlink_to(original)
        invalid = original.with_name("invalid.png")
        invalid.write_bytes(b"not an image")
        for path, reason in [(link, "image_invalid"), (original.name, "image_invalid"),
                             (invalid, "image_invalid")]:
            with self.subTest(path=path):
                self.capture([first, dict(second, path=str(path))], reason=reason)
        other = self.linked()
        for directory in (other, self.gitdir(), self.repo):
            path = directory / "window.png"
            path.write_bytes(original.read_bytes())
            self.capture([dict(first, path=str(path)), second], reason="image_in_checkout")
            path.unlink()
        dirty = self.worker / "dirty"
        dirty.touch()
        self.capture([first, second], reason="tree_dirty")

        dirty.unlink()
        first_head = self.head()
        second_head = self.git("commit-tree", f"{first_head}^{{tree}}", "-p", first_head, "-m", "Advance HEAD")
        env, moved = self.move_head_on_read(second_head)
        before = self.statefile().read_bytes()
        self.capture([first, second], env=env, reason="head_changed")
        self.assertTrue(moved.is_file())
        self.assertEqual(self.head(), second_head)
        self.assertEqual(self.statefile().read_bytes(), before)

        self.install_contract(dict(PLAN, themes=["light", "dark"]))
        cells = tuple(f"{viewport}/expanded/{theme}" for viewport in PLAN["viewports"]
                      for theme in ("light", "dark"))
        items = self.images(serial=4, cells=cells)
        first = Path(items[0]["path"])
        copy = first.with_name("copied-capture.png")
        copy.write_bytes(first.read_bytes())
        for path in (first, copy):
            with self.subTest(duplicate=path.name):
                candidate = deepcopy(items)
                candidate[1]["path"] = str(path)
                self.capture(candidate, reason="image_duplicate")

    def test_changed_and_missing_evidence(self):
        self.capture()
        self.judge()
        section = self.section()
        paths = [(Path(section["captures"]["items"][0]["path"]), "capture"),
                 (Path(section["runs"][-1]["replyPath"]), "reply")]
        for path, kind in paths:
            saved = path.read_bytes()
            path.write_bytes(saved + b" ")
            self.check("invalid", f"{kind}_changed")
            path.unlink()
            self.check("invalid", f"{kind}_missing")
            path.write_bytes(saved)
            self.check("pass", "fresh_pass")


class Judging(VisualFixture):
    def setUp(self):
        super().setUp()
        self.standalone()
        self.install_contract()
        self.capture()

    def test_pass_and_fail_are_recorded(self):
        run = self.start_judge()
        self.register_judge(run)
        stored = self.record_run(run, fenced=True)
        self.assertEqual(stored["verdict"], "PASS")
        self.assertIs(stored["idempotent"], False)
        again = self.record_run(run, fenced=True)
        self.assertIs(again["idempotent"], True)
        self.assertEqual(again["runId"], stored["runId"])
        self.check("pass", "fresh_pass")
        self.capture(serial=2)
        self.check("missing", "captures_not_judged")
        result = self.judge(number=2, failed=True)
        self.assertEqual(result["verdict"], "FAIL")
        self.assertEqual(result["findings"][0]["id"], "F1")
        self.check("failed", "judge_failed")

    def test_invalid_replies(self):
        run = self.start_judge()
        self.register_judge(run)
        good = judge_reply(run)
        cases = [
            ("foreign nonce", dict(good, nonce="foreign"), "reply_foreign"),
            ("foreign digest", dict(good, captureDigest="foreign"), "reply_foreign"),
            ("unknown field", dict(good, extra=True), "reply_invalid"),
            ("missing field", {k: v for k, v in good.items() if k != "verdict"}, "reply_invalid"),
            ("missing cell", dict(good, cells=good["cells"][:1]), "reply_invalid"),
            ("duplicate cell", dict(good, cells=[good["cells"][0]] * 2), "reply_invalid"),
            ("unknown cell", dict(good, cells=[dict(good["cells"][0], cell="other"), good["cells"][1]]),
             "reply_invalid"),
            ("false pass", dict(judge_reply(run, failed=True), verdict="PASS"), "reply_invalid"),
            ("unsupported fail", dict(judge_reply(run, failed=True), findings=[]), "reply_invalid"),
            ("missing observations", dict(good, cells=[dict(row, observed=" ") for row in good["cells"]]),
             "reply_invalid"),
            ("multiple objects", json.dumps(good) * 2, "reply_invalid"),
        ]
        for name, reply, reason in cases:
            with self.subTest(name=name):
                before = self.statefile().read_bytes()
                self.record_run(run, reply=reply, reason=reason)
                self.assertEqual(self.statefile().read_bytes(), before)
        self.visual("judge-start", "--drop")
        self.record_run(run, reason="run_missing")

    def test_frozen_inputs_and_delegate(self):
        self.start_judge("unknown", receipt=False, reason="batch_invalid")
        self.batch("wrong-role", "HOST")
        self.start_judge("wrong-role", receipt=False, reason="batch_invalid")
        run = self.start_judge()
        repeated = self.start_judge(receipt=False)
        for key in ("nonce", "clientRequestId", "role", "headSha", "fingerprint",
                    "contractDigest", "captureDigest", "prompt"):
            self.assertEqual(run[key], repeated[key])
        for text in (run["nonce"], run["captureDigest"], *CELLS):
            self.assertIn(text, run["prompt"])
        self.start_judge("other", reason="run_pending")
        self.install_contract(reason="run_pending")
        self.capture(reason="run_pending")
        self.record_run(run, reason="delegate_mismatch")
        self.register_judge(run, terminalState="active")
        self.record_run(run, reason="delegate_active")
        self.visual("judge-start", "--drop", reason="delegate_active")
        self.register_judge(run, headSha="0" * 40)
        self.record_run(run, reason="delegate_mismatch")
        self.register_judge(run)
        self.commit("ui.css")
        self.record_run(run, reason="head_changed")
        self.visual("judge-start", "--drop")
        self.capture(serial=2)
        self.judge(number=2)

    def test_writer_refuses_a_pass_of_another_run(self):
        old = self.start_judge()
        self.visual("judge-start", "--drop")
        live = self.start_judge("judge-2")
        self.register_judge(live)
        section = self.section()
        path = self.home / ".t3/scratch/visual-gate" / section["gateId"] / "foreign-reply.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(judge_reply(old)))
        payload = dict(self.section()["pendingRun"], taskId="judge-task", replyPath=str(path),
                       replySha256=digest(path), verdict="PASS", findings=[])
        for wrong in (dict(payload, nonce=old["nonce"]), payload):
            with self.subTest(nonce=wrong["nonce"]):
                before = self.statefile().read_bytes()
                result = self.update("finish-run", section["gateId"], section["revision"], wrong)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(self.statefile().read_bytes(), before)
        self.assertEqual(self.record_run(live)["verdict"], "PASS")

    def test_failed_captures_are_not_judged_again(self):
        original = deepcopy(self.images())
        for number in range(1, 66):
            if number > 1:
                self.capture(serial=number)
            self.assertEqual(self.judge(number=number, failed=True)["verdict"], "FAIL")
        self.assertEqual(len(self.section()["failedCaptureDigests"]), 65)
        self.assertEqual(len(self.section()["runs"]), 20)
        self.capture(original, reason="captures_already_failed")
        self.capture(serial=66)
        self.assertEqual(self.judge(number=66)["verdict"], "PASS")
        self.check("pass", "fresh_pass")

        with self.subTest(history="PASS only"):
            self.standalone(force=True)
            self.install_contract()
            for number in range(67, 88):
                self.capture(serial=number)
                newest = self.judge(number=number)
                self.assertEqual(newest["verdict"], "PASS")
            entries = self.section()["runs"]
            self.assertEqual(len(entries), 20)
            self.assertEqual({entry["taskId"] for entry in entries},
                             {f"judge-task-{number}" for number in range(68, 88)})
            self.assertTrue(all(entry["verdict"] == "PASS" for entry in entries))
            self.assertEqual(self.check("pass", "fresh_pass")["runId"], newest["runId"])

    def test_existing_roles(self):
        for number, role in enumerate(("UI_A", "CR_REVIEWER"), start=1):
            with self.subTest(role=role):
                if number > 1:
                    self.capture(serial=number)
                run = self.start_judge(f"judge-{number}", role)
                self.assertEqual(run["role"], role)
                task = f"judge-task-{number}"
                self.register_judge(run, task=task)
                self.assertEqual(self.record_run(run, task=task)["verdict"], "PASS")
