"""Boundaries of the visual gate that the business tests do not reach well."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
from policy import push_guard, test_gate
from visualgate import captures, contract, fingerprint, gate, judge, waiver
from visualgate.contract import Refusal

BLOCK = {
    "platform": "desktop", "prototypeViewport": "1280x800", "viewports": ["1280x800", "1800x1100"], "states": ["open"],
    "themes": ["light"], "rules": {"betweenSizes": "a", "largeWindow": "b", "maxWidthOrCentering": "c", "alignmentSpacing": "d"},
}
CELLS = ["1280x800/open/light", "1800x1100/open/light"]


def plan(**changes):
    block = {k: v for k, v in {**BLOCK, **changes}.items() if v is not None}
    return f"# Plan\n\n```json visual-gate\n{json.dumps(block)}\n```\n".encode()


class Temporary(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def refused(self, reason, function, *args):
        with self.assertRaises(Refusal) as caught:
            function(*args)
        self.assertEqual(caught.exception.reason, reason, caught.exception.message)

    def repository(self, name):
        path = self.root / name
        for args in (["init", "-q", "-b", "main", str(path)],
                     ["-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "x"]):
            subprocess.run(["git", *args], check=True)
        return path


class PlanBlock(Temporary):
    def test_defaults_and_cell_order(self):
        block = contract.parse(plan(states=["b", "a"]))
        self.assertEqual((block["fixedSize"], block["nonUiPaths"]), (True, []))
        self.assertEqual(contract.cells(block)[:3], ["1280x800/b/light", "1280x800/a/light", "1800x1100/b/light"])

    def test_refusals(self):
        body = plan().decode()
        for reason, raw in {
            "block_missing": body.replace("json visual-gate", "json").encode(),
            "block_duplicate": (body + body).encode(),
            "rule_missing": plan(rules={**BLOCK["rules"], "largeWindow": " "}),
            "matrix_incomplete": plan(viewports=["1280x800"]),
        }.items():
            with self.subTest(reason):
                self.refused(reason, contract.parse, raw)
        for name, raw in {
            "open fence": body.rstrip("`\n").encode(), "not UTF-8": b"\xff" + plan(), "duplicate key": body.replace(
                '{"platform"', '{"platform": "web", "platform"').encode(), "unknown field": plan(extra=1),
            "zero size": plan(viewports=["1280x800", "1800x1100", "0x5"]), "twice": plan(themes=["a", "a"]),
            "glob": plan(nonUiPaths=["src/*/"]), "parent": plan(nonUiPaths=["src/../"]), "file": plan(nonUiPaths=["src/a.ts"]),
            "absolute": plan(nonUiPaths=["/src/"]), "text for bool": plan(fixedSize="false"),
            "web sizes from large to compact": plan(platform="web", viewports=["1280x800", "390x844"]),
        }.items():
            with self.subTest(name):
                self.refused("block_invalid", contract.parse, raw)

    def test_fences_follow_markdown(self):
        inner = "~~~~\n" + plan().decode() + "~~~~\n"
        self.refused("block_missing", contract.parse, inner.encode())
        longer = plan().decode().replace("```", "`````").replace("\n`````\n", "\n```````\n")
        self.assertEqual(contract.parse(longer.encode())["platform"], "desktop")

    def test_scope_can_only_grow(self):
        old = contract.parse(plan(nonUiPaths=["docs/"]))
        contract.check_additive(old, contract.parse(plan(states=["open", "empty"])))
        for change in ({"states": ["empty"]}, {"nonUiPaths": ["docs/", "src/"]}, {"fixedSize": False, "nonUiPaths": ["docs/"]}):
            with self.subTest(change):
                self.refused("scope_narrowed", contract.check_additive, old, contract.parse(plan(**change)))


def png(width, height):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)


def jpeg(width, height, before=b"", marker=0xC0):
    return b"\xff\xd8" + before + bytes([0xFF, marker]) + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\0" * 8


class Images(Temporary):
    def test_headers(self):
        app = b"\xff\xe0" + struct.pack(">H", 4) + b"\xff\xc0"  # A marker inside a segment is data.
        for name, data, size in (
            ("png", png(1280, 800), (1280, 800)), ("empty png", png(0, 800), None), ("short png", png(5, 5)[:20], None),
            ("baseline", jpeg(390, 844, app), (390, 844)), ("progressive", jpeg(390, 844, app, 0xC2), (390, 844)),
            ("padding", jpeg(390, 844, b"\xff"), (390, 844)), ("table only", jpeg(390, 844, marker=0xC4), None),
            ("scan before the size", b"\xff\xd8\xff\xda" + jpeg(1, 1)[2:], None), ("short jpeg", jpeg(1, 1)[:8], None),
            ("webp", b"RIFF\0\0\0\0WEBPVP8 ", None),
        ):
            with self.subTest(name):
                self.assertEqual(captures.dimensions(data), size)

    def test_scale(self):
        for size, wanted in (((390, 844), 1), ((1170, 2532), 3), ((1560, 3376), None), ((780, 844), None), ((585, 1266), None)):
            self.assertEqual(captures.scale(size, "390x844/open/light"), wanted, size)

    def entries(self, *sizes):
        result = []
        for number, (cell, size) in enumerate(zip(CELLS, sizes)):
            path = self.root / f"{number}.png"
            path.write_bytes(png(*size) + bytes([number]))
            result.append({"cell": cell, "path": str(path), "settledBy": "waited", "chromeComplete": True})
        return result

    def test_one_scale_and_no_checkout(self):
        block = contract.parse(plan())
        items = captures.collect(block, list(reversed(self.entries((2560, 1600), (3600, 2200)))))
        self.assertEqual([(i["cell"], i["scale"]) for i in items], [(cell, 2) for cell in CELLS])
        self.refused("image_size", captures.collect, block, self.entries((1280, 800), (3600, 2200)))
        same = self.entries((1280, 800), (1800, 1100))
        same[1]["path"] = same[0]["path"]
        self.refused("image_duplicate", captures.collect, block, same)
        entries = self.entries((1280, 800), (1800, 1100))
        (self.root / ".git").write_text("gitdir: elsewhere")
        self.refused("image_in_checkout", captures.collect, block, entries)


class Fingerprint(unittest.TestCase):
    def test_file_selection(self):
        for path, wanted in {
            "Sources/App.swift": True, "README.md": False, "docs/README.md": True, "LICENSE": False, "Tests/AppTests.swift": False,
            "tests/a.go": False, "AppTests/a.swift": False, "src/__tests__/a.ts": False, "src/tests/a.ts": True,
            "src/a.test.ts": False, "test_a.py": False, "a_test.go": False, "tests/theme.css": True, "tests/fixtures/a.JSON": True,
            "Tests.xcassets/x/a.bin": True, "tests/en.lproj/a": True, ".github/a.css": False, ".trellis/a.json": False,
            "server/a.py": False, "server/theme.css": True, "serverless/a.py": True, "Makefile": True,
        }.items():
            with self.subTest(path):
                self.assertEqual(fingerprint.relevant(path, ["server/"]), wanted)


def reply(failed=(), findings=(), verdict="PASS", **changes):
    cells = [{"cell": cell, "observed": "x", "dimensions": {d: "fail" if (cell, d) in failed else "pass" for d in judge.DIMENSIONS}}
             for cell in CELLS]
    return json.dumps({"v": 1, "nonce": "n", "captureDigest": "c", "verdict": verdict, "cells": cells,
                       "findings": list(findings), **changes}).encode()


def finding(number=1, cell=CELLS[1], dimension="spacing", severity="blocking"):
    return {"id": f"F{number}", "cell": cell, "dimension": dimension, "kind": "spacing", "scope": "localized",
            "severity": severity, "evidence": "gap"}


class Verdict(Temporary):
    def verdict(self, raw):
        return judge.verdict(raw, contract.parse(plan()), {"nonce": "n", "captureDigest": "c"})[0]

    def test_computed_from_cells_and_findings(self):
        failed = [(CELLS[1], "spacing")]
        self.assertEqual(self.verdict(reply()), "PASS")
        self.assertEqual(self.verdict(reply(findings=[finding(severity="minor")])), "PASS")
        self.assertEqual(self.verdict(reply(failed, [finding()], "FAIL")), "FAIL")
        self.assertEqual(self.verdict(reply(findings=[finding()], verdict="FAIL")), "FAIL")
        self.assertEqual(self.verdict(b"Here:\n```json\n" + reply() + b"\n```\nDone."), "PASS")

    def test_refusals(self):
        failed = [(CELLS[1], "spacing")]
        half = json.loads(reply())
        for name, raw in {
            "says PASS": reply(failed, [finding()]), "says FAIL": reply(verdict="FAIL"),
            "failure without a finding": reply(failed, verdict="FAIL"), "minor finding": reply(failed, [finding(severity="minor")], "FAIL"),
            "other dimension": reply(failed, [finding(dimension="theme")], "FAIL"),
            "other cell": reply(failed, [finding(cell=CELLS[0])], "FAIL"), "repeated ID": reply(failed, [finding(), finding()], "FAIL"),
            "missing cell": json.dumps({**half, "cells": half["cells"][:1]}).encode(),
            "cell twice": json.dumps({**half, "cells": half["cells"] + half["cells"][:1]}).encode(),
            "extra field": reply(note="x"), "blank evidence": reply(failed, [{**finding(), "evidence": " "}], "FAIL"),
            "prose": b"All good", "two blocks": b"```\n" + reply() + b"\n```\n```\n{}\n```",
        }.items():
            with self.subTest(name):
                self.refused("reply_invalid", self.verdict, raw)
        self.refused("reply_foreign", self.verdict, reply(nonce="other"))


class Coverage(Temporary):
    def test_waiver_names_exactly_the_blocking_findings_of_one_run(self):
        home = mock.patch.dict(os.environ, HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        run = {"taskId": "t", "fingerprint": "f", "contractDigest": "c", "captureDigest": "d"}
        request = {"v": 1, "gateId": "g", "runTaskId": "t", **{k: run[k] for k in waiver.BOUND}, "findings": [finding(1)], "cause": {}}
        name = waiver.identity(request)
        path = waiver.folder("g") / (name + ".json")
        waiver.store(path, json.dumps(request).encode())
        record = {"visualGate": {"waivers": [{"id": name}]}}
        both = [finding(1), finding(2)]
        for label, wanted, args in (
            ("exact", name, (record, "g", run, [finding(1), finding(3, severity="minor")])), ("one more finding", None, (record, "g", run, both)),
            ("no approval", None, (None, "g", run, [finding(1)])), ("other captures", None, (record, "g", {**run, "captureDigest": "e"}, [finding(1)])),
            ("other run", None, (record, "g", {**run, "taskId": "u"}, [finding(1)])),
        ):
            with self.subTest(label):
                self.assertEqual(waiver.covering(*args), wanted)
        waiver.store(path, json.dumps({**request, "findings": both}).encode())
        self.assertIsNone(waiver.covering(record, "g", run, both))


class Regression(Temporary):
    def test_limit_of_25_percent(self):
        repo = self.repository("repo")
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("T3_")}, "HOME": str(self.root),
               "T3_AUTONOMOUS_STATE_DIR": str(self.root / "sessions")}
        script = ["bash", str(ROOT / "scripts/t3-autonomous-state.sh")]

        def run(*args):
            return subprocess.run([*script, *args], cwd=repo, env=env, capture_output=True, text=True)
        self.assertEqual(run("enable", "--target-branch", "main", "--coordinator", "C").returncode, 0)
        images = {}
        for side in ("before", "after"):
            path = self.root / side
            path.write_bytes(side.encode())
            images[side] = {"path": str(path), "sha256": hashlib.sha256(side.encode()).hexdigest()}
        for accepted, faithful, direction, allowed in (
            (100, 125, "lower-is-better", True), (100, 124.9, "lower-is-better", False), (0.1, 0.125, "lower-is-better", True),
            (60, 45, "higher-is-better", True), (60, 45.1, "higher-is-better", False), (100, 200, "higher-is-better", False),
        ):
            cause = {"type": "performance-regression", "summary": "s", "metric": "m", "unit": "u", "direction": direction,
                     "command": "c", "conditions": "c", "accepted": accepted, "faithful": faithful}
            item = {k: v for k, v in finding().items() if k != "severity"}
            request = {"v": 1, "gateId": "g", "runTaskId": "t", "fingerprint": "0" * 64, "contractDigest": "1" * 64,
                       "captureDigest": "2" * 64, "findings": [{**item, **images}], "cause": cause}
            asked = {"category": waiver.CATEGORY, "threadId": "T", "threadLink": "L", "summary": "s", "rationale": "r",
                     "availableOptions": ["a"], "recommendedChoice": waiver.token(waiver.identity(request)),
                     "evidence": {"a": "b"}, "visualWaiver": {"request": request}}
            with self.subTest(accepted=accepted, faithful=faithful):
                source = self.root / "input.json"
                source.write_text(json.dumps(asked))
                done = run("evaluate-risk", "--coordinator", "C", "--file", str(source))
                self.assertEqual(done.returncode, 0 if allowed else 1, done.stdout + done.stderr)


class Release(Temporary):
    def state(self, repo, stage, branch="main"):
        return {"taskBranch": branch, "worktreeRoot": str(repo), "stage": stage, "taskMeta": {"modelConfig": {}},
                "ownership": {"allDelegates": []}, "visualGate": None}

    def test_release_table(self):
        repo = self.repository("repo")
        directory = repo / ".git"
        subprocess.run(["git", "-C", repo, "branch", "other"], check=True)
        gate.write_marker(directory, {"worker": str(repo), "branch": "main", "coordinator": "", "task": ""})
        archive = directory / (gate.STATE + ".archived-1")
        for checked_out, stage, archived, refs, wanted in (
            ("main", "stage3-cr-pr", False, (), "contract_missing"), ("main", "completed", False, (), "contract_missing"),
            ("main", None, True, (), "state_missing"), ("other", "stage3-cr-pr", False, (), "contract_missing"),
            ("other", "completed", False, (), "released"), ("other", "cleaned-up", False, ("other",), "released"),
            ("other", "completed", False, ("main",), "contract_missing"), ("other", None, True, (), "released"),
            ("other", None, False, (), "state_missing"), ("other", "damaged", True, (), "state_unreadable"),
            ("--detach", "completed", False, (), "contract_missing"),
        ):
            with self.subTest(checked_out=checked_out, stage=stage, archived=archived, refs=refs):
                subprocess.run(["git", "-C", repo, "switch", "-q", checked_out], check=True)
                for path in (archive, directory / gate.STATE, directory / gate.RELEASE):
                    path.unlink(missing_ok=True)
                if stage:
                    (directory / gate.STATE).write_text("{" if stage == "damaged" else json.dumps(self.state(repo, stage)))
                if archived:
                    archive.write_text(json.dumps(self.state(repo, "cleaned-up")))
                    (directory / gate.RELEASE).write_text(archive.name + "\n")
                self.assertEqual(gate.evaluate(repo, "HEAD", "publish", refs=refs)["reason"], wanted)

    def test_released_worktree_pushes_other_branches_only(self):
        repo = self.repository("repo")
        directory = repo / ".git"
        gate.write_marker(directory, {"worker": str(repo), "branch": "main", "coordinator": "", "task": ""})
        (directory / gate.STATE).write_text(json.dumps(self.state(repo, "completed")))
        for branch, codes in (("main", ["push_destination_unresolved", "push_visual_gate", "push_bulk", "push_source_unresolved"]),
                              ("other", [None, None, "push_bulk", "push_source_unresolved"])):
            subprocess.run(["git", "-C", repo, "switch", "-q", *([] if branch == "main" else ["-c"]), branch], check=True)
            for command, code in zip(('git -C "$X" push', "git push", "git push --all", "git push origin $X"), codes):
                with self.subTest(branch=branch, command=command):
                    trace = test_gate.PushTrace(repo)
                    test_gate.expand_commands(command, repo, trace=trace)
                    refusal = push_guard.refusal(trace.gated(repo), repo)
                    self.assertEqual(refusal and refusal[0], code)

    def test_marker_and_children(self):
        repo, child = self.repository("repo"), self.root / "child"
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "-b", "child", child], check=True)
        self.assertEqual(gate.evaluate(child, "HEAD", "publish")["reason"], "no_marker")
        marker = {"worker": str(repo), "branch": "main", "coordinator": "", "task": ""}
        for directory in (gate.git_dir(child), repo / ".git"):
            gate.write_marker(directory, marker)
        state = repo / ".git" / gate.STATE
        state.write_text(json.dumps(self.state(repo, "completed")))
        self.assertEqual(gate.evaluate(child, "HEAD", "publish")["reason"], "contract_missing")
        state.write_text(json.dumps(self.state(repo, "stage1-planning", "next")))
        self.assertEqual(gate.evaluate(child, "HEAD", "publish")["reason"], "leftover_child")
        self.assertEqual(gate.evaluate(repo, "HEAD", "publish")["reason"], "state_mismatch")
        for raw in ("{", "[]", json.dumps({"v": 1}), json.dumps(dict(v=1, owner="rel", branch="main", coordinator="", task=""))):
            (repo / ".git" / gate.MARKER).write_text(raw)
            self.assertEqual(gate.evaluate(repo, "HEAD", "publish")["reason"], "marker_invalid", raw)

    def test_every_reason_names_a_next_step(self):
        self.assertIn("reason", gate.evaluate(self.root / "missing", "HEAD", "publish"))
        self.assertEqual(gate.evaluate(self.root / "missing", "HEAD", "publish")["reason"], "evaluator_error")


class Trace(Temporary):
    def targets(self, command):
        trace = test_gate.PushTrace(self.root)
        self.assertEqual(test_gate.expand_commands(command, self.root, trace=trace), test_gate.expand_commands(command, self.root))
        return [(p["directory"] and os.path.relpath(p["directory"], self.root), p["gitDir"]) for p in trace.pushes]

    def test_targets(self):
        (self.root / "a/b").mkdir(parents=True)
        for command, wanted in {
            "git push": [(".", None)], "git -C a -C b push": [("a/b", None)], "git push -C a": [(".", None)],
            "git -c x.y=z --no-pager push": [(".", None)], "git log push": [], "git stash push": [], "echo git push": [],
            "cd a && git push": [("a", None)], "cd a; git push": [("a", None)], "cd gone; git push": [(".", None)],
            "cd gone && git push": [("gone", None)], "cd a; cd -; git push": [(".", None)], "pushd a; popd; git push": [(".", None)],
            "(cd a); git push": [(".", None)], "(cd a; git push)": [("a", None)], "bash -c 'cd a; git push'": [("a", None)],
            "env -C a git push": [("a", None)], "cd a; bash <<E\ngit push\nE": [("a", None)], "x=$(git -C a push)": [("a", None)],
            "git --git-dir=a push": [(".", "a")], "GIT_DIR=a git --git-dir b push": [(".", "b")], "GIT_DIR=a git push": [(".", "a")],
            "GIT_DIR=a; git push": [(".", None)], "GIT_DIR=a; export GIT_DIR; git push": [(".", "a")],
            "export GIT_DIR=a; bash -c 'git push'; unset GIT_DIR; git push": [(".", "a"), (".", None)],
            "export GIT_DIR=a; env -i git push": [(".", None)], "env GIT_DIR=a sh -c 'eval git push'": [(".", "a")],
            'cd "$X"; git push': [(None, None)], "git -C $(git rev-parse --show-toplevel) push": [(None, None)],
            "git -C `pwd` push": [(None, None)], "git -C */b push": [(None, None)], f'git -C "$X" -C {self.root} push': [(".", None)],
        }.items():
            with self.subTest(command):
                self.assertEqual(self.targets(command), wanted)

    def test_nesting_limit(self):
        self.assertEqual(self.targets("eval " * 6 + "git push"), [(".", None)])
        self.assertEqual(self.targets("eval " * 7 + "git push"), [(None, None)])
        self.assertEqual(self.targets("eval " * 7 + "git status"), [])

    def test_git_directory_opens_no_file(self):
        repo = self.repository("repo")
        (repo / "sub").mkdir()
        linked = self.root / "linked"
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "--detach", linked], check=True)
        trace = test_gate.PushTrace(self.root)
        self.assertEqual(trace.git_directory(repo / "sub"), repo / ".git")
        self.assertEqual(trace.git_directory(self.root, "repo/.git"), repo / ".git")
        for directory, selector in ((linked, None), (self.root, "linked/.git"), (self.root, "$X"), (None, None), (self.root, None)):
            self.assertIsNone(trace.git_directory(directory, selector))
        private = repo / ".git/worktrees/linked"
        trace.seen[str(linked)] = ({"worktreeRoot": linked, "gitDir": private}, None)
        self.assertEqual(trace.git_directory(linked), private)
        self.assertEqual(trace.git_directory(self.root, "linked/.git"), private)

    def test_push_arguments(self):
        for words, wanted in {
            "origin HEAD:x": (set(), "origin", ["HEAD:x"]), "-fn origin": ({"--dry-run"}, "origin", []),
            "-ofoo origin a": (set(), "origin", ["a"]), "-o n origin a": (set(), "origin", ["a"]), "-do x o a": ({"--delete"}, "o", ["a"]),
            "--dry o": ({"--dry-run"}, "o", []), "--dry-run --no-dry-run o": (set(), "o", []), "--receive-pack x o a": ({"--receive-pack"}, "o", ["a"]),
            "o tag v1 -- -x": (set(), "o", ["refs/tags/v1", "-x"]), "--mirr": ({"--mirror"}, None, []),
        }.items():
            with self.subTest(words):
                self.assertEqual(push_guard.arguments(words.split()), wanted)


if __name__ == "__main__":
    unittest.main()
