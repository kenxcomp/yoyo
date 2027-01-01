"""Unit tests of the cleanup targets: the reason table, prompts, evidence, facts and planned rows, with real Git."""
from datetime import datetime, timedelta, timezone
from itertools import product
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import test_cleanup_admission_unit as settlement
from cleanup_targets import (choice, claims, commands, eligibility, facts as local, journal, mutations, observe,
                             planning, prompts, reasons, remote, store, usage)
from communication import groups
from inquiry import probe, wire
from policy import cleanup_preferences
from policy.cleanup_preferences import TARGETS
from retirement import evidence, gitfacts, ledger

HOSTED, REPOSITORY = "ssh://git@github.com/sample/repo.git", "sample/repo"
ALL = dict.fromkeys(TARGETS, True)
THREAD = "thread-main"
SHA = "a" * 40


def flags(*names):
    return {name: name in names for name in TARGETS}


def pull(number, branch, head, *, state="MERGED", base="main", cross=False):
    return {"url": f"https://github.com/{REPOSITORY}/pull/{number}", "state": state, "baseRefName": base,
            "headRefName": branch, "headRefOid": head, "isCrossRepository": cross}


class TargetsFixture(unittest.TestCase):
    """A repository with a task worktree and a hosted origin. SSH leads to a local bare repository, and `gh` to a file."""

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="cleanup-targets-")))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin, self.main, self.bare = self.tmp / "bin", self.tmp / "main", self.tmp / "origin.git"
        self.home = self.tmp / "home"
        for path in (self.bin, self.home):
            path.mkdir()
        self.pulls = []
        self.ssh_log = self.tmp / "ssh-calls"
        self.shim("ssh-stub", f'''printf '%s\\n' "$*" >> {shlex.quote(str(self.ssh_log))}
case "$*" in *upload-pack*) exec git upload-pack {self.bare};; *receive-pack*) exec git receive-pack {self.bare};; esac''')
        self.shim("gh", f'exec {sys.executable} -B {self.tmp / "gh.py"} "$@"')
        (self.tmp / "gh.py").write_text(GH.format(data=str(self.tmp / "pulls.json")))
        self.threads = self.tmp / "threads"
        self.threads.mkdir()
        self.shim("t3", f'exec cat "{self.threads}/$3.json"')
        settings = {name: value for name, value in os.environ.items() if not name.startswith(("GIT_", "T3_"))}
        environment = {**settings, "HOME": str(self.home), "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                       "GIT_CONFIG_NOSYSTEM": "1", "GIT_SSH_COMMAND": str(self.bin / "ssh-stub"),
                       "GIT_SSH_VARIANT": "simple"}
        self.start(patch.dict(os.environ, environment, clear=True))
        self.caller = dict(os.environ)
        self.git("init", "-q", "-b", "main", self.main, at=self.tmp)
        for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false"),
                            ("gc.auto", "0")):
            self.git("config", name, value)
        self.commit("base", at=self.main)
        self.git("clone", "-q", "--bare", self.main, self.bare, at=self.tmp)
        self.git("remote", "add", "origin", HOSTED)
        self.network = remote.Network(self.caller)
        gitfacts.isolate_environment()
        self.path = self.tree("one")

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def shim(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def git(self, *args, at=None, ok=(0,)):
        proc = subprocess.run(["git", *map(str, args)], cwd=at or self.main, capture_output=True, text=True)
        self.assertIn(proc.returncode, ok, (args, proc.stdout, proc.stderr))
        return proc.stdout.strip()

    def commit(self, name, text="text\n", *, at=None):
        at = Path(at or self.path)
        (at / name).write_text(text)
        self.git("add", "-f", name, at=at)
        self.git("commit", "-qm", f"Add {name}", at=at)
        return self.git("rev-parse", "HEAD", at=at)

    def tree(self, name, *, merged=True):
        """A pushed worktree `feat/<name>`. Its merge into `main` is pushed too."""
        path = self.tmp / "trees" / name
        path.parent.mkdir(exist_ok=True)
        self.git("worktree", "add", "-q", "-b", f"feat/{name}", path)
        self.commit(f"{name}.txt", at=path)
        self.push(f"feat/{name}")
        if merged:
            self.git("merge", "-q", "--no-ff", "-m", "Merge", f"feat/{name}")
            self.push("main")
        return path

    def push(self, *refs):
        self.git("push", "-q", self.bare, *refs)

    def head(self, at=None):
        return self.git("rev-parse", "HEAD", at=at or self.path)

    def thread(self, name, **fields):
        """A thread that the CLI of the host shows."""
        data = {"threadId": name, "archived": False, "settled": False, "status": "running", "activeRunId": "run:x:ordinal:1",
                "latestRunId": f"run:thread:{name}:ordinal:1", "worktreePath": str(self.path), "pendingRequestCount": 0,
                "runCount": 1, **fields}
        (self.threads / f"{name}.json").write_text(json.dumps({"thread": data}))

    def host(self, directory, *names):
        """The listing of the active threads, as the caller saves it."""
        request = evidence._active_children("local")
        rows = [{"threadId": name, "title": name, "projectId": "p", "status": "running", "archived": False,
                 "settled": False, "pinned": False, "parentThreadId": None, "worktreePath": None,
                 "latestRunId": f"run:thread:{name}:ordinal:1", "waitingForInput": False, "pendingBackgroundTasks": []}
                for name in names]
        (directory / "raw").mkdir(exist_ok=True)
        (directory / "raw" / f"{request['id']}.json").write_text(json.dumps(
            {"projectId": None, "threads": rows, "nextCursor": None, "total": len(rows)}))

    def repository(self):
        return local.Repository.load(self.main)

    def evidence_directory(self):
        return Path(tempfile.mkdtemp(prefix="evidence-", dir=self.tmp))

    def answer_pulls(self, *rows):
        (self.tmp / "pulls.json").write_text(json.dumps(rows))

    def observe(self, directory, *, path=None, target="main"):
        """(need, answer of `collect`) for planning one worktree."""
        repository = self.repository()
        subject = planning.subject_at(repository, str(path or self.path), target)
        found = planning.destination(self.network, repository.main)
        need = planning.need(("plan",), [subject], found)
        return need, observe.collect(directory, need, self.network, repository.main)

    def plan(self, chosen=None, *, path=None, target="main", clears_untracked=True, **fields):
        """{target: row} of a plan with new evidence."""
        repository = self.repository()
        subject = planning.subject_at(repository, str(path or self.path), target)
        found, directory = planning.destination(self.network, repository.main), self.evidence_directory()
        need = planning.need(("plan",), [subject], found)
        observe.collect(directory, need, self.network, repository.main)
        case = planning.case_of(repository, subject, found, observe.load(directory, need), **fields)
        return {row["target"]: row for row in planning.rows(case, chosen or ALL,
                                                                       clears_untracked=clears_untracked)[0]}

    def reasons(self, *args, **kwargs):
        return [row["reason"] for row in self.plan(*args, **kwargs).values()]

    def group(self, target="main", lead="lead", *, status="active"):
        """The record of a Project Group in this repository."""
        found = groups.bootstrap(self.main, target_ref=f"refs/heads/{target}", lead_thread=lead, project="p",
                                 inherit_prefs=False)
        path = next(path for path in (self.main / ".git/t3-project-groups-v1/groups").glob("*.json")
                    if json.loads(path.read_text())["leadThreadId"] == lead)
        path.write_text(json.dumps({**json.loads(path.read_text()), "status": status}))
        return found


GH = '''import json, sys
args = sys.argv[1:]
value = lambda name: args[args.index(name) + 1] if name in args else None
assert args[:2] == ["pr", "list"] and value("--repo") == "github.com/sample/repo"
try:
    rows = json.load(open({data!r}))
except FileNotFoundError:
    rows = []
if rows == ["fail"]:
    sys.exit(1)
rows = [row for row in rows if value("--head") in (None, row["headRefName"]) and value("--base") in (None, row["baseRefName"])
        and value("--state") in ("all", row["state"].lower())]
print(json.dumps(rows[:int(value("--limit"))]))
'''


class ReasonTable(unittest.TestCase):
    def test_every_code_has_one_veto_and_one_transition(self):
        for code, row in reasons.TABLE.items():
            with self.subTest(code=code):
                self.assertIn(row.veto, (reasons.ALL, reasons.LOCAL, ("localBranch",), ("remoteBranch",), ()))
                self.assertIn(row.transition, (reasons.VOID, reasons.CONTINUE))
                self.assertTrue(row.text)
        void = {code for code, row in reasons.TABLE.items() if row.transition == reasons.VOID}
        self.assertTrue(all(reasons.TABLE[code].veto == reasons.ALL for code in void))
        self.assertFalse(void & {"worktree_in_use", "remote_unreachable", "remote_destination_ambiguous",
                                 "evidence_unreadable", "worktree_locked", "remote_rejected"})
        self.assertEqual([code for code in reasons.TABLE if reasons.status_of(code) == "skipped"],
                         ["no_origin", "already_absent"])

    def test_a_finding_retains_exactly_its_veto(self):
        found = reasons.Findings()
        found.add("worktree_locked", "locked")
        self.assertEqual(found.of("worktree"), ("worktree_locked", "locked"))
        self.assertEqual(found.of("localBranch")[0], "worktree_retained")
        self.assertIsNone(found.of("remoteBranch"))
        found.add("pr_open", "open")
        self.assertEqual([found.of(target)[0] for target in TARGETS], ["pr_open"] * 3)
        found = reasons.Findings()
        found.add("merge_unproven", "only on origin", "remoteBranch")
        self.assertEqual([found.of(target) and found.of(target)[0] for target in TARGETS], [None, None, "merge_unproven"])


class ChoiceFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = store.Store(Path(folder.name).resolve())
        self.view = cleanup_preferences.view({"global_layer": {}, "project": {}}, "p" * 64)

    def ask(self, thread=THREAD, subjects=("task:g/t",), view=None):
        return prompts.ask(self.store, choice.TASK, thread, list(subjects), view or self.view)

    def native(self, prompt, *numbers, **fields):
        labels = prompt["labels"]["en"]
        return {"channel": "native", "promptId": prompt["promptId"], "threadId": THREAD,
                "question": f"Which? {prompt['promptId']}", "options": labels,
                "selected": [labels[number - 1] for number in numbers], "answered": True, **fields}

    def seal(self, prompt, answer, thread=THREAD):
        return prompts.seal(self.store, prompt["promptId"], thread, answer)


class Choices(ChoiceFixture):
    def test_the_decoder_accepts_only_the_closed_form(self):
        good = {"version": 1, "workflow": choice.TASK, "targets": flags("worktree"), "source": "saved",
                "profile": {"scope": "global", "digest": "0" * 64}, "selection": None}
        self.assertEqual(choice.decode(good, choice.TASK), good)
        user = {**good, "source": "user", "profile": None, "selection": {"id": "x", "digest": "0" * 64}}
        self.assertEqual(choice.decode(user, choice.TASK), user)
        for change in ({"version": True}, {"version": 2}, {"workflow": choice.COORDINATOR}, {"source": "agent"},
                       {"targets": {**ALL, "worktree": 1}}, {"targets": {"worktree": True}}, {"profile": None},
                       {"selection": {"id": "x", "digest": "0" * 64}}, {"extra": 1},
                       {"profile": {"scope": "thread", "digest": "0" * 64}}, {"profile": {"scope": "global", "digest": "x"}}):
            with self.subTest(change=change), self.assertRaises(choice.Refused) as caught:
                choice.decode({**good, **change}, choice.TASK)
            self.assertEqual(caught.exception.code, "choice_invalid")

    def test_the_identity_is_null_exactly_for_an_empty_choice(self):
        identity = {"worktreePath": "/w", "taskBranch": "b", "expectedHeadSha": SHA, "targetRef": "refs/heads/main",
                    "ignored": {"copies": [], "unknown": []}}
        self.assertEqual(choice.decode_identity(identity, ALL), identity)
        self.assertIsNone(choice.decode_identity(None, flags()))
        detached = {**identity, "taskBranch": None}
        self.assertEqual(choice.decode_identity(detached, flags("worktree")), detached)
        for value, chosen in ((None, ALL), (identity, flags()), (detached, ALL), ({**identity, "expectedHeadSha": "a"}, ALL),
                              ({**identity, "worktreePath": "w"}, ALL), ({**identity, "targetRef": "main"}, ALL),
                              ({**identity, "ignored": {"copies": []}}, ALL), ({**identity, "more": 1}, ALL)):
            with self.subTest(value=value), self.assertRaises(choice.Refused) as caught:
                choice.decode_identity(value, chosen)
            self.assertEqual(caught.exception.code, "identity_invalid")

    def test_a_saved_profile_answers_without_a_record(self):
        values = {**flags("worktree"), "dontAskAgain": True}
        view = cleanup_preferences.view({"global_layer": {choice.TASK: values}, "project": {}}, "")
        found = self.ask(view=view)
        self.assertEqual((found["status"], found["choice"]["targets"]), ("saved", flags("worktree")))
        self.assertFalse(self.store.root.exists())

    def test_a_native_answer_seals_one_selection(self):
        prompt = self.ask()
        self.assertIn(prompt["promptId"], prompt["text"]["zh"])
        found = self.seal(prompt, self.native(prompt, 1, 3, 4))
        self.assertEqual((found["status"], found["targets"]), ("sealed", flags("worktree", "remoteBranch")))
        self.assertEqual(found["save"]["value"], {**flags("worktree", "remoteBranch"), "dontAskAgain": True})
        self.assertEqual(self.seal(prompt, self.native(prompt, 1))["reason"], "prompt_answered")
        record = choice.find_selection(self.store, found["choice"], "task:g/t", "one")
        self.assertEqual(record["id"], found["selectionId"])

    def test_refused_native_answers_leave_the_prompt_live(self):
        prompt = self.ask()
        for reason, answer in (
                ("options_mismatch", self.native(prompt, options=["a", "b", "c", "d"], selected=[])),
                ("options_mismatch", self.native(prompt, question="Which?")),
                ("answer_missing", self.native(prompt, answered=False)),
                ("answer_unclear", self.native(prompt, selected=["Everything"])),
                ("answer_unclear", self.native(prompt, 1, 1)), ("thread_mismatch", self.native(prompt, threadId="other")),
                ("answer_unreadable", {"channel": "relay"}), ("answer_unreadable", [])):
            with self.subTest(reason=reason, answer=answer):
                self.assertEqual(self.seal(prompt, answer), {
                    "status": "refused", "promptId": prompt["promptId"], "reason": reason})
        self.assertEqual(self.seal(prompt, self.native(prompt))["targets"], flags())

    def test_a_new_prompt_supersedes_and_an_old_one_expires(self):
        first, other, second = self.ask(), self.ask("another"), self.ask()
        self.assertEqual(self.seal(first, self.native(first, 1))["reason"], "prompt_superseded")
        self.assertEqual(self.seal(other, self.native(other, 1), "another")["reason"], "thread_mismatch")
        self.assertEqual(self.seal(second, self.native(second, 1), "another")["reason"], "thread_mismatch")
        self.assertEqual(self.seal({"promptId": "cleanup-prompt-0"}, {})["reason"], "prompt_unknown")
        later = datetime.now(timezone.utc) + timedelta(hours=25)
        with patch.object(prompts, "_now", return_value=later):
            self.assertEqual(self.seal(second, self.native(second, 1))["reason"], "prompt_expired")

    def test_each_subject_of_a_selection_serves_one_request(self):
        prompt = self.ask(subjects=("task:g/a", "task:g/b"))
        chosen = self.seal(prompt, self.native(prompt, 1))["choice"]
        choice.consume(self.store, chosen, "task:g/a", "command-1")
        choice.consume(self.store, chosen, "task:g/a", "command-1")
        choice.consume(self.store, chosen, "task:g/b", "command-2")
        for change, subject, code in (({}, "task:g/a", "selection_consumed"), ({}, "task:g/c", "selection_subject"),
                                      ({"targets": ALL}, "task:g/a", "selection_mismatch"),
                                      ({"selection": {"id": chosen["selection"]["id"], "digest": "0" * 64}}, "task:g/a",
                                       "selection_unknown"),
                                      ({"selection": {"id": "../x", "digest": "0" * 64}}, "task:g/a", "selection_unknown")):
            with self.subTest(code=code), self.assertRaises(choice.Refused) as caught:
                choice.consume(self.store, {**chosen, **change}, subject, "command-3")
            self.assertEqual(caught.exception.code, code)

    def test_a_damaged_record_is_no_selection(self):
        prompt = self.ask()
        found = self.seal(prompt, self.native(prompt, 1))
        path = self.store.root / store.SELECTIONS / f"{found['selectionId']}.json"
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        path.write_text(path.read_text().replace('"worktree":true', '"worktree":false'))
        with self.assertRaises(choice.Refused) as caught:
            choice.find_selection(self.store, {**found["choice"], "targets": flags()}, "task:g/t")
        self.assertEqual(caught.exception.code, "selection_unknown")


class NumberedReplies(ChoiceFixture):
    """The pages have the shape of `t3_thread_read` with view `messages`."""

    def setUp(self):
        super().setUp()
        self.items, self.runs = [], []

    def item(self, kind, run, text, **fields):
        number, at = len(self.items) + 1, f"2026-01-01T00:00:{len(self.items):02d}.000Z"
        run_id = f"run:thread:{THREAD}:ordinal:{run}"
        if all(row["runId"] != run_id for row in self.runs):
            self.runs.append({"runId": run_id, "requestedAt": at})
        human = {"messageId": f"message:{number}", "createdBy": "user", "creationSource": "web"}
        self.items.append({"position": number, "type": kind, "runId": run_id, "text": text, "updatedAt": at,
                           **(human if kind == "user_message" else {}), **fields})

    def answer(self, prompt, reply="1, 2", *, shown=None, **fields):
        self.items, self.runs = [], []
        self.item("user_message", 1, "Clean up")
        self.item("assistant_message", 1, shown or f"Here it is:\n{prompt['text']['zh']}\nThanks.")
        self.item("user_message", 2, reply, **fields)
        self.item("assistant_message", 2, "Thank you?")

    def pages(self):
        return {"channel": "numbered", "pages": [{"thread": {"threadId": THREAD}, "items": self.items, "hasMore": False,
                                                  "earlierPosition": None, "recentRuns": self.runs}]}

    def test_numbers_in_every_accepted_form(self):
        for reply, numbers in (("0", ()), (" 1 2 ", (1, 2)), ("1，3、4", (1, 3, 4)), ("4", (4,)), ("3,2", (2, 3))):
            with self.subTest(reply=reply):
                prompt = self.ask()
                self.answer(prompt, reply)
                self.items[2]["messageId"] = f"message:{reply}"
                found = self.seal(prompt, self.pages())
                self.assertEqual(found["targets"], {name: number in numbers for number, name in enumerate(TARGETS, 1)}, found)
                self.assertEqual(found["remember"], 4 in numbers)

    def test_every_other_reply_is_refused(self):
        prompt = self.ask()
        text = prompt["text"]["en"]
        for reason, reply, fields in (
                ("answer_unclear", "1 1", {}), ("answer_unclear", "0 1", {}), ("answer_unclear", "5", {}),
                ("answer_unclear", "12", {}), ("answer_unclear", "yes, 1", {}), ("answer_unclear", "", {}),
                ("answer_cut", "1", {"textTruncated": True}), ("answer_not_human", "1", {"createdBy": "agent"}),
                ("answer_not_human", "1", {"creationSource": "mcp"}), ("answer_not_human", "1", {"senderThreadId": "x"}),
                ("answer_not_human", "1", {"messageId": "scheduled-task-message:1"}),
                ("answer_queued", "1", {"updatedAt": "2026-01-01T00:01:00.000Z"}),
                ("prompt_not_shown", "1", {"shown": "Which targets?"}),
                ("prompt_not_shown", "1", {"shown": text.replace("\n", " ")}),
                ("prompt_not_alone", "1", {"shown": text + "\nShall I also merge?"}),
                ("prompt_not_alone", "1", {"shown": text + "\n1) Merge it"})):
            with self.subTest(reason=reason, reply=reply, fields=fields):
                self.answer(prompt, reply, **fields)
                self.assertEqual(self.seal(prompt, self.pages())["reason"], reason)

    def test_the_reply_follows_the_prompt_directly(self):
        prompt = self.ask()
        self.answer(prompt)
        self.items = self.items[:2]
        self.assertEqual(self.seal(prompt, self.pages())["reason"], "answer_missing")
        self.item("assistant_message", 5, "By the way")
        self.item("user_message", 6, "1")
        self.assertEqual(self.seal(prompt, self.pages())["reason"], "answer_not_next")
        self.answer(prompt)
        self.item("user_message", 7, "Wait")
        self.assertEqual(self.seal(prompt, self.pages())["reason"], "answer_not_next")
        self.assertEqual(self.seal(prompt, {"channel": "numbered", "pages": []})["reason"], "answer_unreadable")

    def test_one_message_seals_one_record(self):
        first = self.ask()
        self.answer(first)
        self.assertEqual(self.seal(first, self.pages())["status"], "sealed")
        second = self.ask()
        self.answer(second)
        self.assertEqual(self.seal(second, self.pages())["reason"], "answer_used")

    def test_a_prompt_turn_that_is_not_shown_from_its_start(self):
        """An earlier item of the same run can hold another question that the number answers."""
        prompt = self.ask()
        self.items, self.runs = [], []
        self.item("user_message", 1, "Clean up")
        self.item("assistant_message", 1, "Merge it?\n1. Yes")
        self.item("assistant_message", 1, prompt["text"]["en"])
        self.item("user_message", 2, "1")
        self.assertEqual(self.seal(prompt, self.pages())["reason"], "prompt_not_alone")
        answer = self.pages()
        newest, older = dict(answer["pages"][0]), dict(answer["pages"][0])
        newest.update(items=self.items[2:], earlierPosition=3)
        self.assertEqual(self.seal(prompt, {**answer, "pages": [newest]})["reason"], "prompt_not_shown")
        older.update(items=self.items[:2])
        self.assertEqual(self.seal(prompt, {**answer, "pages": [newest, older]})["reason"], "prompt_not_alone")

    def test_a_message_of_another_run_inside_the_prompt_turn(self):
        prompt = self.ask()
        self.items, self.runs = [], []
        self.item("user_message", 1, "Clean up")
        self.item("assistant_message", 1, "One moment.")
        self.item("user_message", 2, "Wait")
        self.item("assistant_message", 1, prompt["text"]["en"])
        self.item("user_message", 3, "1")
        self.assertEqual(self.seal(prompt, self.pages())["reason"], "answer_not_next")

    def test_both_languages_in_one_turn(self):
        prompt = self.ask()
        self.answer(prompt, shown="\n".join(prompt["text"].values()))
        self.assertEqual(self.seal(prompt, self.pages())["status"], "sealed")


class Destinations(TargetsFixture):
    def code(self):
        found = planning.destination(self.network, str(self.main))
        return found.code if isinstance(found, remote.Unavailable) else found

    def test_one_destination_and_no_url_in_any_text(self):
        found = self.code()
        self.assertEqual((found.url, found.hosted), (HOSTED, ("github.com", REPOSITORY)))
        self.assertNotIn("ssh://", repr(found))
        self.git("remote", "set-url", "origin", "https://user:secret@github.com/sample/repo.git")
        self.assertNotIn("secret", repr(self.code()))
        self.assertNotEqual(self.code().routing, found.routing)
        self.git("remote", "remove", "origin")
        self.assertIsNone(self.code())

    def test_every_ambiguous_configuration_is_refused(self):
        for args in (("remote.origin.mirror", "true"), ("remote.origin.pushurl", "ssh://git@github.com/other/repo.git"),
                     ("url.ssh://git@example.com/.insteadOf", "ssh://git@github.com/"),
                     (f"remote.{HOSTED}.proxy", "x")):
            with self.subTest(args=args):
                self.git("config", *args)
                expected = "remote_destination_ambiguous"
                if args[0].endswith("insteadOf"):
                    # The rewritten URL is final. Only a second rewrite would lead elsewhere.
                    self.assertEqual(self.code().host, "example.com")
                    self.git("config", "url.ssh://git@third.example/.pushInsteadOf", "ssh://git@example.com/")
                self.assertEqual(self.code(), expected)
                for name in {args[0], "url.ssh://git@third.example/.pushInsteadOf"}:
                    self.git("config", "--unset-all", name, ok=(0, 5))
        self.git("remote", "set-url", "--add", "origin", "ssh://git@github.com/sample/two.git")
        self.assertEqual(self.code(), "remote_destination_ambiguous")

    def test_network_git_keeps_the_transport_and_drops_the_repository_of_the_caller(self):
        network = remote.Network({**self.caller, "GIT_DIR": "/nonexistent", "GIT_NAMESPACE": "x", "GIT_INDEX_FILE": "/x"})
        found = remote.observe(network, str(self.main), remote.destination(network, str(self.main)))
        self.assertEqual((found.default, found.tip("feat/one")), ("main", self.head()))
        self.assertTrue(self.ssh_log.read_text())
        self.assertEqual({"GIT_DIR", "GIT_NAMESPACE", "GIT_INDEX_FILE"} & network.environment.keys(), set())
        self.assertEqual(network.environment["GIT_TERMINAL_PROMPT"], "0")

    def test_exact_names_are_not_mixed_up_with_longer_ones(self):
        self.git("branch", "deep/feat/one", "main~1")
        self.push("deep/feat/one")
        target = self.code()
        self.assertEqual(remote.observe(self.network, str(self.main), target, ["feat/one", "gone"]).tips,
                         {"feat/one": self.head()})

    def test_ports_and_nested_paths_distinguish_repositories(self):
        """C13: fetch and push URLs must preserve endpoint, full path, case, and absolute vs relative SSH semantics."""
        for fetch_url, push_url, allowed in (
                ("ssh://git@github.com:2222/sample/repo.git", "ssh://git@github.com:2223/sample/repo.git", False),
                ("ssh://git@github.com:2222/sample/repo.git", "git@github.com:sample/repo.git", False),
                ("ssh://git@github.com:2222/sample/repo.git", "https://github.com/sample/repo.git", False),
                ("https://gitlab.example.com/group/sub/repo-a.git", "https://gitlab.example.com/group/sub/repo-b.git", False),
                ("git@gitlab.example.com:group/sub/repo-a.git", "https://gitlab.example.com/group/sub/repo-b.git", False),
                ("https://gitlab.example.com/group/sub/repo-a.git", "git@gitlab.example.com:group/sub/repo-a.git", False),
                ("ssh://git@server.example/srv/Team/repo.git", "ssh://git@server.example/srv/team/repo.git", False),
                ("git@server.example:Team/repo.git", "git@server.example:team/repo.git", False),
                ("git@server.example:/srv/team/repo.git", "git@server.example:srv/team/repo.git", False),
                ("ssh://git@server.example/srv/team/repo.git", "git@server.example:srv/team/repo.git", False),
                ("ssh://git@server.example/srv/team/repo.git", "ssh://git@server.example/srv/team/repo", False),
                ("alice@server.example:team/repo.git", "bob@server.example:team/repo.git", False),
                ("git@github.com:/sample/repo.git", "git@github.com:sample/repo.git", False),
                ("https://github.com/sample/repo.git", "git@github.com:sample/repo.git", True),
                ("https://github.com:443/sample/repo", "ssh://git@github.com:22/sample/repo.git", True),
                ("https://gitlab.com/group/sub/repo-a.git", "git@gitlab.com:group/sub/repo-a.git", True)):
            with self.subTest(fetch=fetch_url, push=push_url):
                self.git("remote", "set-url", "origin", fetch_url)
                self.git("remote", "set-url", "--push", "origin", push_url)
                found = self.code()
                if allowed:
                    self.assertIsInstance(found, remote.Destination)
                    self.assertEqual(found.url, push_url)
                else:
                    self.assertEqual(found, "remote_destination_ambiguous")

    def test_trailing_newline_repository_path_is_refused(self):
        """C13: two bare repositories differing only by a trailing newline cannot alias."""
        sibling = self.tmp / "sibling.git"
        newline_repo = self.tmp / "sibling.git\n"
        for repo_path in (sibling, newline_repo):
            self.git("init", "--bare", "-q", repo_path)
            self.git("push", "-q", repo_path, "main", "feat/one")
        self.git("remote", "set-url", "origin", str(newline_repo))
        self.assertEqual(self.code(), "remote_destination_ambiguous")
        self.assertTrue(bool(self.git("ls-remote", "--heads", sibling, "feat/one")))


class Observations(TargetsFixture):
    def kinds(self, answer):
        return sorted(row["kind"] for row in answer["missing"])

    def test_a_first_collection_needs_no_caller(self):
        directory = self.evidence_directory()
        need, answer = self.observe(directory)
        self.assertEqual(answer["missing"], [])
        self.assertEqual(len(answer["written"]), 3)
        self.assertEqual(sorted(row["kind"] for row in observe.requests(need)),
                         ["target_origin", "target_pr_base", "target_pr_head"])
        found = observe.load(directory, need)
        self.assertEqual((found.missing, found.pull_requests), ([], {"feat/one": []}))
        self.assertEqual(found.origin.tip("feat/one"), self.head())
        self.assertNotIn("ssh://", "".join(path.read_text() for path in directory.glob("*.json")))

    def chain(self, directory, need, *pages):
        """Save the pages in `raw`, and collect again."""
        request = observe._request(need.uses, *observe._pages(need.destination))
        self.raw(directory, request, list(pages))
        return self.observe(directory)[1]

    def raw(self, directory, request, result):
        (directory / "raw").mkdir(exist_ok=True)
        (directory / "raw" / f"{request['id']}.json").write_text(json.dumps(result))

    def page(self, *rows, cursor=None, truncated=False):
        return {"pullRequests": [{"url": row["url"], "state": row["state"].lower(), "headBranch": row["headRefName"],
                                  "baseBranch": row["baseRefName"]} for row in rows],
                "nextCursor": cursor, "truncated": truncated}

    def test_without_gh_the_host_pages_and_their_reads_replace_it(self):
        self.answer_pulls("fail")
        directory, head = self.evidence_directory(), self.head()
        need, answer = self.observe(directory)
        self.assertEqual(self.kinds(answer), ["target_pr_pages"])
        self.assertEqual(self.kinds({"missing": observe.load(directory, need).missing}), ["target_pr_pages"])
        mine, other = pull(1, "feat/one", head), pull(2, "feat/two", head)
        answer = self.chain(directory, need, self.page(other, cursor="2", truncated=True), self.page(mine))
        self.assertEqual([(row["kind"], row["args"]) for row in answer["missing"]],
                         [("target_pr", {"repository": REPOSITORY, "number": 1})])
        read = {"host": "github.com", "repository": REPOSITORY, "number": 1, "url": mine["url"], "state": "merged",
                "isDraft": False, "headBranch": "feat/one", "baseBranch": "main", "headSha": head}
        self.raw(directory, answer["missing"][0], read)
        self.assertEqual(self.observe(directory)[1]["missing"], [])
        found = observe.load(directory, need).pull_requests["feat/one"]
        self.assertEqual([(row["url"], row["head"], row["fork"]) for row in found], [(mine["url"], head, False)])

    def test_every_gap_in_a_page_chain_is_unusable(self):
        self.answer_pulls("fail")
        mine, foreign = pull(1, "feat/one", SHA), {**pull(1, "feat/one", SHA), "url": "https://github.com/a/b/pull/1"}
        for name, pages in {
            "cut last page": [self.page(mine, truncated=True)], "missing page": [self.page(mine, cursor="2")],
            "page after the end": [self.page(mine), self.page()], "foreign": [self.page(foreign)],
            "repeated cursor": [self.page(cursor="2"), self.page(cursor="2"), self.page()],
            "no field": [{"pullRequests": [], "nextCursor": None}],
            "host error": [{"_tag": "OrchestratorMcpFailure", "code": "x"}]}.items():
            with self.subTest(name):
                directory = self.evidence_directory()
                need, _answer = self.observe(directory)
                self.assertEqual(self.kinds(self.chain(directory, need, *pages)), ["target_pr_pages"])

    def test_a_cut_gh_list_is_no_answer(self):
        self.answer_pulls(*(pull(number, "feat/one", SHA) for number in range(101)))
        self.assertEqual(self.kinds(self.observe(self.evidence_directory())[1]), ["target_pr_pages"])

    def test_the_third_vain_collection_exhausts_a_request(self):
        self.answer_pulls("fail")
        directory = self.evidence_directory()
        for expected in (["target_pr_pages"], ["target_pr_pages"], []):
            need, answer = self.observe(directory)
            self.assertEqual(self.kinds(answer), expected)
        found = observe.load(directory, need)
        self.assertEqual((found.missing, found.pull_requests), ([], {}))

    def test_old_and_foreign_files_are_no_evidence(self):
        directory = self.evidence_directory()
        need, _answer = self.observe(directory)
        with patch.object(evidence, "now", return_value=datetime.now(timezone.utc) + timedelta(minutes=16)):
            self.assertEqual(len(observe.load(directory, need).missing), 3)
        path = next(directory.glob("target_origin-*.json"))
        path.write_text(path.read_text().replace('"default": "main"', '"default": "work"'))
        self.assertEqual(self.kinds({"missing": observe.load(directory, need).missing}), ["target_origin"])

    def test_an_unreachable_origin_is_an_answer(self):
        self.shim("ssh-stub", "exit 1")
        directory = self.evidence_directory()
        need, answer = self.observe(directory)
        self.assertEqual(answer["missing"], [])
        self.assertEqual(observe.load(directory, need).origin.code, "remote_unreachable")


class PlannedRows(TargetsFixture):
    def test_a_merged_task_can_lose_all_three(self):
        rows = self.plan()
        self.assertEqual([row["disposition"] for row in rows.values()], ["delete"] * 3, rows)
        self.assertEqual({row["expectedSha"] for row in rows.values()} | {row["observedSha"] for row in rows.values()},
                         {self.head()})
        self.assertEqual(rows["worktree"]["path"], str(self.path))
        self.assertEqual(rows["remoteBranch"]["ref"], "refs/heads/feat/one")

    def test_the_selection_decides_only_its_own_targets(self):
        self.assertEqual(self.reasons(flags()), ["not_selected"] * 3)
        self.assertEqual(self.reasons(flags("remoteBranch")), ["not_selected", "not_selected", None])
        self.assertEqual(self.reasons(flags("localBranch")), ["not_selected", "worktree_retained", "not_selected"])

    def expect(self, code, change, undo, **fields):
        """A shared reason keeps every selected target, also in a remote-only selection."""
        with self.subTest(code):
            change()
            try:
                self.assertEqual(self.reasons(**fields), [code] * 3)
                self.assertEqual(self.reasons(flags("remoteBranch"), **fields)[2], code)
            finally:
                undo()

    def test_every_shared_reason_of_the_worktree(self):
        private = Path(self.git("rev-parse", "--absolute-git-dir", at=self.path))
        tracked = self.path / "one.txt"
        self.expect("tracked_changes", lambda: tracked.write_text("new"), lambda: tracked.write_text("text\n"))
        self.expect("untracked_changes", (self.path / "new").touch, (self.path / "new").unlink)
        for flag in ("assume-unchanged", "skip-worktree"):
            self.expect("index_visibility_unknown",
                        lambda: self.git("update-index", f"--{flag}", "one.txt", at=self.path),
                        lambda: self.git("update-index", f"--no-{flag}", "one.txt", at=self.path))
        for name in local.OPERATIONS:
            self.expect("git_operation_active", (private / name).touch, (private / name).unlink)
        self.expect("protected_checkout", lambda: None, lambda: None, protected=(str(self.path),))

    def test_a_bisect_keeps_everything_also_with_a_detached_head(self):
        self.git("bisect", "start", at=self.path)
        self.assertEqual(self.reasons(), ["git_operation_active"] * 3)
        self.git("bisect", "bad", at=self.path)
        self.commit("later", at=self.main)
        self.git("bisect", "good", "HEAD~1", at=self.path)
        self.git("checkout", "-q", "--detach", "HEAD~1", at=self.path)
        self.assertEqual(self.reasons(flags("remoteBranch"))[2], "git_operation_active")

    def test_every_shared_reason_of_the_branch(self):
        self.expect("protected_branch", lambda: None, lambda: None, target="feat/one")
        other = self.tmp / "other"
        self.expect("branch_checked_out", lambda: self.git("worktree", "add", "-qf", other, "feat/one"),
                    lambda: self.git("worktree", "remove", other))
        self.git("worktree", "add", "-q", "--detach", other, "main")
        private = Path(self.git("rev-parse", "--absolute-git-dir", at=other))
        (private / "rebase-merge").mkdir()
        (private / "rebase-merge" / "head-name").write_text("refs/heads/feat/one\n")
        shutil.rmtree(other)        # A registration without its folder reserves the branch too.
        self.assertEqual(self.reasons(), ["branch_checked_out"] * 3)

    def test_every_shared_reason_of_origin(self):
        bare = lambda *args: self.git(*args, at=self.bare)
        tip = bare("rev-parse", "main~1")
        self.expect("remote_tip_moved", lambda: bare("update-ref", "refs/heads/feat/one", tip),
                    lambda: bare("update-ref", "refs/heads/feat/one", self.head()))
        self.expect("protected_branch", lambda: bare("symbolic-ref", "HEAD", "refs/heads/feat/one"),
                    lambda: bare("symbolic-ref", "HEAD", "refs/heads/main"))
        self.expect("default_branch_unproven", lambda: bare("update-ref", "--no-deref", "HEAD", tip),
                    lambda: bare("symbolic-ref", "HEAD", "refs/heads/main"))
        self.shim("ssh-stub", "exit 1")
        self.assertEqual(self.reasons(), ["remote_unreachable"] * 3)
        self.git("config", "remote.origin.mirror", "true")
        self.assertEqual(self.reasons(), ["remote_destination_ambiguous"] * 3)

    def test_an_absent_remote_branch_and_a_missing_origin(self):
        self.git("update-ref", "-d", "refs/heads/feat/one", at=self.bare)
        self.assertEqual(self.reasons(), [None, None, "already_absent"])
        self.git("remote", "remove", "origin")
        self.assertEqual(self.reasons(), [None, None, "no_origin"])

    def test_the_order_of_the_merge_proof(self):
        path = self.tree("two", merged=False)
        head = self.head(path)
        for code, rows in (("merge_unproven", ()), (None, (pull(1, "feat/two", head),)),
                           ("pr_open", (pull(1, "feat/two", head), pull(2, "feat/two", head, state="OPEN", base="next"))),
                           (None, (pull(1, "feat/two", head), pull(2, "feat/two", SHA, state="OPEN", cross=True))),
                           ("commits_after_merge", (pull(1, "feat/two", self.git("rev-parse", "main")),)),
                           ("merge_unproven", (pull(1, "feat/two", head, base="next"),)),
                           ("merge_unproven", (pull(1, "feat/two", SHA, state="CLOSED"),))):
            with self.subTest(code=code, rows=rows):
                if code == "commits_after_merge":
                    self.git("merge", "-q", "main", at=path)
                    self.push("feat/two")
                self.answer_pulls(*rows)
                self.assertEqual(self.reasons(path=path), [code] * 3)

    def test_two_merged_pull_requests_and_a_commit_after_the_last_one(self):
        path = self.tree("two", merged=False)
        first, second = self.head(path), self.commit("more", at=path)
        self.push("feat/two")
        rows = pull(1, "feat/two", first), pull(2, "feat/two", second)
        self.answer_pulls(*rows)
        self.assertEqual(self.reasons(path=path), [None] * 3)
        # The content is on the target branch, but nobody has merged this commit.
        self.commit("last", at=path)
        self.push("feat/two")
        self.git("merge", "-q", "--squash", "feat/two")
        self.git("commit", "-qm", "Squash")
        self.push("main")
        self.assertEqual(self.reasons(path=path), ["commits_after_merge"] * 3)

    def test_a_squash_counts_by_its_content(self):
        path = self.tree("two", merged=False)
        self.git("merge", "-q", "--squash", "feat/two")
        self.git("commit", "-qm", "Squash")
        # Only the local target branch has it, so nothing is proven for origin.
        self.assertEqual(self.reasons(path=path), [None, None, "merge_unproven"])
        self.push("main")
        self.assertEqual(self.reasons(path=path), [None] * 3)

    def test_a_proof_that_only_origin_has(self):
        path = self.tree("two", merged=False)
        clone = self.tmp / "clone"
        self.git("clone", "-q", self.bare, clone, at=self.tmp)
        for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid")):
            self.git("config", name, value, at=clone)
        self.git("merge", "-q", "--no-ff", "-m", "Merge", "origin/feat/two", at=clone)
        self.git("push", "-q", "origin", "main", at=clone)
        rows = self.plan(path=path)
        self.assertEqual([row["reason"] for row in rows.values()], ["merge_unproven"] * 3)
        self.assertIn("git fetch", rows["worktree"]["detail"])
        self.git("fetch", "-q", self.bare, "main")      # The object is here now, and no ref names it.
        self.assertEqual(self.reasons(path=path), [None] * 3)

    def test_an_open_pull_request_on_the_branch_keeps_only_the_remote_one(self):
        self.answer_pulls(pull(3, "feat/three", SHA, state="OPEN", base="feat/one"))
        self.assertEqual(self.reasons(), [None, None, "pr_base_open"])

    def test_unknown_pull_requests_keep_everything(self):
        self.answer_pulls("fail")
        self.assertEqual(self.reasons(), ["evidence_unreadable"] * 3)

    def test_a_detached_worktree_has_no_branch_to_delete(self):
        self.git("checkout", "-q", "--detach", at=self.path)
        rows = self.plan()
        self.assertEqual([row["reason"] for row in rows.values()], [None, "not_selected", "not_selected"])
        self.assertIsNone(rows["localBranch"]["ref"])

    def test_the_target_branch_of_an_active_group_is_protected(self):
        self.group("feat/one", status="closed")
        self.assertEqual(self.reasons(), [None] * 3)
        self.group("feat/one", "another")
        for chosen in (ALL, flags("remoteBranch")):
            self.assertEqual(self.reasons(chosen)[2], "protected_branch")
        self.assertEqual(self.reasons(), ["protected_branch"] * 3)

    def test_a_registration_without_a_path_holds_its_branch(self):
        """Git does not list it, and `update-ref` would delete the branch under it."""
        self.git("worktree", "add", "-q", "--force", self.tmp / "trees/two", "feat/one")
        for label, spoil in (("empty", lambda file: file.write_text("")), ("missing", lambda file: file.unlink())):
            with self.subTest(label):
                spoil(self.main / ".git/worktrees/two/gitdir")
                rows = self.plan()
                self.assertEqual([row["reason"] for row in rows.values()], ["branch_checked_out"] * 3)
                self.assertIn(str(self.main / ".git/worktrees/two"), rows["localBranch"]["detail"])

    def test_a_lock_keeps_the_worktree_and_its_branch(self):
        self.git("worktree", "lock", self.path)
        self.assertEqual(self.reasons(), ["worktree_locked", "worktree_retained", None])


class Obstacles(unittest.TestCase):
    """Every combination of the obstacles that can meet in one worktree."""
    CODES = {"untracked": "untracked_changes", "large": "ignored_files_present", "locked": "worktree_locked",
             "tracked": "tracked_changes", "base": "pr_base_open"}

    def rows(self, present, clears_untracked):
        result = eligibility.Result(observed=dict.fromkeys(TARGETS, SHA))
        for name, code in self.CODES.items():
            if name in present:
                result.findings.add(code, name)
        if "ignored" in present:
            result.inventory.unknown.append("x.log")
        case = eligibility.Case(None, eligibility.Subject("/tree", "feat/one", SHA, "main"), object(), None, [])
        with patch.object(planning, "examine", return_value=result):
            found, _inventory = planning.rows(case, ALL, clears_untracked=clears_untracked)
        return [(row["disposition"], row["reason"]) for row in found]

    @staticmethod
    def expected(present, clears_untracked):
        """[(disposition, the reasons that are true)] by the meaning of each obstacle."""
        is_waiting = "untracked" in present and clears_untracked
        shared = {code for name, code in (("tracked", "tracked_changes"), ("untracked", "untracked_changes"))
                  if name in present and not (name == "untracked" and clears_untracked)}
        hard = shared | {code for name, code in (("locked", "worktree_locked"), ("large", "ignored_files_present"))
                         if name in present}
        waiting = ("conditional", {"untracked_changes"})
        if hard:
            worktree, branch = ("keep", hard), ("keep", shared or {"worktree_retained"})
        elif is_waiting:
            worktree = branch = waiting
        elif "ignored" in present:
            worktree, branch = ("conditional", {"ignored_files_present"}), ("conditional", {"worktree_retained"})
        else:
            worktree = branch = ("delete", {None})
        blocking = shared | ({"pr_base_open"} if "base" in present else set())
        return [worktree, branch, ("keep", blocking) if blocking else waiting if is_waiting else ("delete", {None})]

    def test_each_combination_names_a_reason_that_stays(self):
        names = (*self.CODES, "ignored")
        for picked, clears_untracked in product(product((False, True), repeat=len(names)), (False, True)):
            present = {name for name, is_there in zip(names, picked) if is_there}
            with self.subTest(present=sorted(present), clears_untracked=clears_untracked):
                for (way, reason), (expected, true) in zip(self.rows(present, clears_untracked),
                                                           self.expected(present, clears_untracked)):
                    self.assertEqual(way, expected)
                    self.assertIn(reason, true)


class Inventories(TargetsFixture):
    def test_a_name_that_no_report_can_show_keeps_everything(self):
        with patch.object(local, "_ignored", return_value=["caf\udce9"]):
            self.assertEqual(self.reasons(), ["evidence_unreadable"] * 3)

    def setUp(self):
        super().setUp()
        (self.main / ".git/info/exclude").write_text("build/\n.env\n*.log\n")

    def put(self, name, text="same", *, both=True):
        for root in (self.path, self.main) if both else (self.path,):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)

    def test_copies_do_not_block_and_the_rest_waits_for_the_cleanup(self):
        self.put(".env")
        self.put("build/a/one")
        rows = self.plan()
        self.assertEqual(rows["worktree"]["inventory"], {"copies": [".env", "build/a/one"], "unknown": []})
        self.assertEqual(rows["worktree"]["disposition"], "delete")
        self.put("build/two", both=False)
        rows = self.plan()
        self.assertEqual(rows["worktree"]["inventory"], {"copies": [".env"], "unknown": ["build/"]})
        self.assertEqual([(row["disposition"], row["reason"]) for row in rows.values()], [
            ("conditional", "ignored_files_present"), ("conditional", "worktree_retained"), ("delete", None)])

    def dispositions(self, *args, **fields):
        return [(row["disposition"], row["reason"]) for row in self.plan(*args, **fields).values()]

    def test_a_kept_worktree_shows_its_inventory_too(self):
        self.put(".env")
        (self.path / "one.txt").write_text("changed")
        row = self.plan()["worktree"]
        self.assertEqual((row["disposition"], row["reason"]), ("keep", "tracked_changes"))
        self.assertEqual(row["inventory"], {"copies": [".env"], "unknown": []})
        self.assertEqual(self.plan(flags("remoteBranch"))["worktree"]["inventory"], {"copies": [], "unknown": []})

    def test_untracked_files_make_every_row_conditional(self):
        """The task cleanup can remove them, and then the same operation deletes the targets with the shown copies."""
        self.put(".env")
        (self.path / "scratch").touch()
        waiting, unselected = ("conditional", "untracked_changes"), ("keep", "not_selected")
        rows = self.plan()
        self.assertEqual(self.dispositions(), [waiting] * 3)
        cleared, after = "deleted only if the task cleanup has cleared scratch, kept otherwise", \
            "deleted only after the worktree, kept otherwise"
        self.assertEqual([rows[name]["detail"] for name in TARGETS], [cleared, after, cleared])
        self.assertEqual(rows["worktree"]["inventory"], {"copies": [".env"], "unknown": []})
        self.assertEqual(self.dispositions(flags("remoteBranch")), [unselected, unselected, waiting])
        self.assertEqual(self.dispositions(flags("localBranch")), [unselected, ("keep", "worktree_retained"), unselected])
        self.put("x.log", both=False)
        rows = self.plan()
        self.assertEqual(self.dispositions(), [waiting] * 3)
        self.assertIn("scratch and the ignored x.log", rows["worktree"]["detail"])
        # Only the worktree waits for the ignored file, and the local branch waits for the worktree.
        self.assertEqual([rows[name]["detail"] for name in TARGETS[1:]], [after, cleared])
        self.assertEqual(rows["worktree"]["inventory"], {"copies": [".env"], "unknown": ["x.log"]})

    def test_a_retirement_keeps_what_untracked_files_retain(self):
        (self.path / "scratch").touch()
        self.assertEqual(self.dispositions(clears_untracked=False), [("keep", "untracked_changes")] * 3)

    def test_another_obstacle_beside_untracked_files_stays(self):
        """The row names what the task cleanup cannot clear."""
        waiting = ("conditional", "untracked_changes")
        (self.path / "scratch").touch()
        self.git("worktree", "lock", self.path)
        self.assertEqual(self.dispositions(), [("keep", "worktree_locked"), ("keep", "worktree_retained"), waiting])
        self.assertEqual(self.dispositions(clears_untracked=False)[1:], [("keep", "untracked_changes")] * 2)
        self.git("worktree", "unlock", self.path)
        with patch.object(local, "INVENTORY_ENTRIES", 0):
            self.put(".env")
            self.assertEqual(self.dispositions(), [("keep", "ignored_files_present"), ("keep", "worktree_retained"), waiting])
        self.answer_pulls(pull(3, "feat/three", SHA, state="OPEN", base="feat/one"))
        self.assertEqual(self.dispositions(), [waiting, waiting, ("keep", "pr_base_open")])
        (self.path / "one.txt").write_text("changed")
        self.assertEqual(self.dispositions(), [("keep", "tracked_changes")] * 3)

    def test_only_a_regular_file_with_the_same_bytes_is_a_copy(self):
        self.put("x.log")
        for name, change in {
            "content": lambda: (self.path / "x.log").write_text("Same"),
            "symlink": lambda: (self.path / "x.log").symlink_to(self.main / "x.log"),
            "fifo": lambda: os.mkfifo(self.path / "x.log"),
            "missing": lambda: (self.main / "x.log").unlink()}.items():
            with self.subTest(name):
                self.put("x.log")
                if name in ("symlink", "fifo"):
                    (self.path / "x.log").unlink()
                change()
                self.assertEqual(local.inventory(str(self.path), str(self.main)).shown()["copies"], [])
                (self.path / "x.log").unlink()

    def test_a_folder_behind_a_symlink_and_a_nested_repository_are_unknown(self):
        (self.path / "build").mkdir()
        (self.path / "build/one").write_text("same")
        (self.tmp / "elsewhere").mkdir()
        (self.tmp / "elsewhere/one").write_text("same")
        (self.main / "build").symlink_to(self.tmp / "elsewhere")
        self.assertEqual(local.inventory(str(self.path), str(self.main)).unknown, ["build/"])
        (self.main / "build").unlink()
        shutil.copytree(self.path / "build", self.main / "build")
        for root in (self.path, self.main):
            self.git("init", "-q", root / "build/nested")
        self.assertEqual(local.inventory(str(self.path), str(self.main)).unknown, ["build/"])

    def test_too_many_entries_keep_the_worktree(self):
        for number in range(local.INVENTORY_ENTRIES + 1):
            self.put(f"{number}.log")
        self.assertEqual([row["reason"] for row in self.plan().values()],
                         ["ignored_files_present", "worktree_retained", None])
        self.assertEqual(self.plan()["worktree"]["disposition"], "keep")
        with patch.object(local, "INVENTORY_BYTES", 8), self.assertRaises(local.TooLarge):
            (self.main / ".git/info/exclude").write_text("1.log\n2.log\n3.log\n")
            local.inventory(str(self.path), str(self.main))


class Usage(TargetsFixture):
    def work_in(self, path):
        proc = subprocess.Popen(["sleep", "60"], cwd=path)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return f"{proc.pid} sleep"

    def test_a_process_inside_uses_the_worktree(self):
        self.assertEqual(usage.processes(str(self.path)), [])
        self.work_in(self.main)
        self.assertEqual(usage.processes(str(self.path)), [])
        found = self.work_in(self.path)
        self.assertEqual(usage.processes(str(self.path)), [found])
        # A child of this very run is its own reader.
        self.assertEqual(usage.processes(str(self.path), exempt_self=True), [])

    def test_the_wait_ends_with_the_process(self):
        self.work_in(self.path)
        seen = [["process"], []]
        with patch.object(usage, "_inside", side_effect=lambda *_: [SimpleNamespace(pid=1, program="x")] if seen.pop(0) else []), \
                patch.object(usage, "POLL_SECONDS", 0):
            self.assertEqual(usage.processes(str(self.path), deadline=time.monotonic() + 60), [])
        self.assertEqual(seen, [])

    def test_unreadable_processes_are_no_answer(self):
        with patch.object(probe, "processes", side_effect=probe.Unverifiable("ps failed")), \
                self.assertRaises(local.Unreadable):
            usage.processes(str(self.path))

    def test_threads_below_the_worktree_count(self):
        reads = {"a": {"worktreePath": str(self.path)}, "b": {"worktreePath": str(self.main)}, "c": None,
                 "d": {"worktreePath": None}, "e": {"worktreePath": str(self.path / "sub")}}
        self.assertEqual(usage.threads(str(self.path), reads), ["a", "e"])


class Resources(TargetsFixture):
    def test_a_lockfile_is_closed_only_when_it_is_missing_for_certain(self):
        folder = self.tmp / "locks"
        folder.mkdir()
        row = {"resource": {"kind": wire.LOCKFILE, "id": str(folder / "x.lock")}, "lifetime": "task"}
        self.assertFalse(local._is_open(row, None))
        (folder / "x.lock").touch()
        self.assertTrue(local._is_open(row, None))
        if os.geteuid():
            folder.chmod(0)
            self.addCleanup(folder.chmod, 0o700)
            self.assertTrue(local._is_open(row, None))


class Claims(TargetsFixture):
    def repository_with(self, *uses, orphans=(), unreadable=()):
        return SimpleNamespace(common=self.main / ".git", uses=uses, orphans=orphans, unreadable=unreadable)

    def use(self, *, is_open=True, leftovers=(), path=None, status="active", **intent):
        return SimpleNamespace(group={"groupId": "g", "leadThreadId": "lead", "status": status}, task_id="t", is_open=is_open,
                               leftovers=lambda: leftovers, task={"worktreePath": path or str(self.path)}, flow={},
                               intent=intent)

    def test_only_an_unsettled_task_of_somebody_else_owns_the_worktree(self):
        run = lambda *uses, **fields: claims.running(self.repository_with(*uses), str(self.path), **fields)
        self.assertIn("g/t", run(self.use()))
        self.assertIn("g/t", run(self.use(is_open=False, leftovers=("x",))))
        self.assertIn("g/t", run(self.use(is_open=False)))
        self.assertIn("g/t", run(self.use(is_open=False, leftovers=("x",), status="closed")))
        self.assertIsNone(run(self.use(is_open=False, settled=True)))
        self.assertIsNone(run(self.use(is_open=False, status="closed")))
        self.assertIsNone(run(self.use(path=str(self.main))))
        self.assertIsNone(run(self.use(), task=("g", "t")))
        self.assertIsNone(run(self.use(), coordinator="lead"))

    def test_an_unreadable_record_may_own_it(self):
        self.assertIn("x.json", claims.running(self.repository_with(unreadable=[("x.json", "damaged")]), str(self.path)))
        folder = self.main / ".git" / ledger.DIRECTORY
        folder.mkdir(mode=0o700)
        self.assertIsNone(claims.running(self.repository_with(), str(self.path)))
        (folder / "one.json").write_text("{")
        self.assertIn("ledger", claims.running(self.repository_with(), str(self.path)))

    def test_an_orphaned_flow_record_owns_its_worker(self):
        record = {"worker": str(self.path), "event": "task.started", "coordinator": "lead", "task": "t"}
        self.assertIn("t", claims.running(self.repository_with(orphans=[record]), str(self.path)))
        self.assertIsNone(claims.running(self.repository_with(orphans=[{**record, "event": "task.completed"}]),
                                         str(self.path)))


class Crash(BaseException):
    """The end of the process. Nothing of the run may follow it."""


class ExecutorFixture(TargetsFixture):
    """The standalone entry through the functions of the commands."""

    def setUp(self):
        super().setUp()
        self.thread(THREAD)
        self.chosen = ALL
        self.start(patch.object(cleanup_preferences, "read", side_effect=self.view))

    @property
    def context(self):
        return commands.Context(self.main, self.network)

    def view(self, _project):
        values = {**(self.chosen or ALL), "dontAskAgain": True}
        return cleanup_preferences.view({"global_layer": {choice.TASK: values}, "project": {}}, "")

    def prepare(self, chosen=None, *, path=None, target="main", collections=1):
        self.chosen = chosen or ALL
        path, directory = path or self.path, self.evidence_directory()
        for _again in range(collections):
            commands.collect(self.context, directory, worktree=path, thread=THREAD, target=target)
        value = choice.saved(self.view("")["profiles"][choice.TASK], choice.TASK)
        return commands.prepare(self.context, path, THREAD, value, directory, target)

    def audit(self, name):
        self.assertEqual(commands.audited(self.context, name), {"status": "audited", "operationId": name})
        return name

    def operation(self, *args, **kwargs):
        """A prepared operation after the end of the task cleanup."""
        answer = self.prepare(*args, **kwargs)
        self.assertEqual(answer["status"], "prepared", answer)
        return self.audit(answer["operationId"])

    def usable(self, name, *active):
        directory = self.evidence_directory()
        commands.collect(self.context, directory, operation=name)
        self.host(directory, THREAD, *active)
        self.assertEqual(commands.collect(self.context, directory, operation=name)["missing"], [])
        return directory

    def execute(self, name, directory=None):
        return commands.run(self.context, directory or self.usable(name), operation=name)

    def outcome(self, answer):
        self.assertEqual(answer["status"], "finished", answer)
        return [(row["status"], row["reason"]) for row in answer["rows"]]

    def left(self, path=None, branch="feat/one"):
        """What is still there of the three targets."""
        path = path or self.path
        heads = self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/").split("\n")
        origin = self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/", at=self.bare).split("\n")
        self.assertIn("main", heads)
        self.assertIn("main", origin)
        listed = str(path) in self.git("worktree", "list", "--porcelain")
        self.assertEqual(listed, path.exists())
        return [listed, branch in heads, branch in origin]

    def record(self, name):
        return self.context.book.read(name)


DONE, NOT_SELECTED = ("deleted", None), ("retained", "not_selected")


class Execution(ExecutorFixture):
    def test_the_selection_decides_what_goes(self):
        for number, chosen in enumerate((ALL, flags("worktree"), flags("remoteBranch"), flags("worktree", "localBranch"))):
            with self.subTest(chosen=chosen):
                path = self.tree(f"t{number}")
                self.thread(THREAD, worktreePath=str(path))
                answer = self.execute(self.operation(chosen, path=path))
                self.assertEqual(self.outcome(answer), [DONE if chosen[name] else NOT_SELECTED for name in TARGETS], answer)
                self.assertEqual(self.left(path, f"feat/t{number}"), [not chosen[name] for name in TARGETS])
                self.assertEqual([row["attribution"] for row in answer["rows"]],
                                 ["executor" if chosen[name] else None for name in TARGETS])

    def test_an_empty_choice_ends_at_once(self):
        name = self.operation(flags())
        answer = commands.run(self.context, "/nonexistent", operation=name)
        self.assertEqual(self.outcome(answer), [NOT_SELECTED] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_a_finished_operation_answers_the_same_again(self):
        name = self.operation()
        first = self.execute(name)
        self.git("branch", "feat/one", "main")
        self.assertEqual(commands.run(self.context, "/nonexistent", operation=name), first)
        self.assertEqual(self.left(), [False, True, False])
        self.assertEqual(len(first["report"]), 3)
        self.assertNotIn("ssh://", json.dumps(self.record(name)) + json.dumps(first))

    def test_a_local_branch_stays_with_its_worktree(self):
        answer = self.execute(self.operation(flags("localBranch")))
        self.assertEqual(self.outcome(answer), [NOT_SELECTED, ("retained", "worktree_retained"), NOT_SELECTED])
        self.assertEqual(self.left(), [True] * 3)

    def test_changes_after_the_preparation(self):
        """D4, D8 and D12: each fact is read again, and only the listed targets stay."""
        (self.main / ".git/info/exclude").write_text("*.log\n")
        (self.main / "old.log").write_text("same")
        cases = {
            "commit": (lambda: self.commit("later"), "local_tip_moved", 3),
            "untracked": (lambda: (self.path / "new").touch(), "untracked_changes", 3),
            "bisect": (lambda: self.git("bisect", "start", at=self.path), "git_operation_active", 3),
            "lock": (lambda: self.git("worktree", "lock", self.path), "worktree_locked", 1),
            "copy": (lambda: (self.path / "old.log").write_text("same"), "ignored_files_present", 1),
            "origin": (lambda: self.git("remote", "set-url", "origin", "ssh://git@github.com/other/repo.git"),
                       "confirmed_facts_changed", 3),
            "remote tip": (lambda: self.git("update-ref", "refs/heads/feat/one", "main", at=self.bare),
                           "remote_tip_moved", 3),
            "default": (lambda: (self.git("branch", "next", "main", at=self.bare),
                                 self.git("symbolic-ref", "HEAD", "refs/heads/next", at=self.bare)),
                        "confirmed_facts_changed", 3),
        }
        for number, (label, (change, code, count)) in enumerate(cases.items()):
            with self.subTest(label):
                self.setUp()
                (self.main / ".git/info/exclude").write_text("*.log\n")
                (self.main / "old.log").write_text("same")
                name = self.operation()
                directory = self.usable(name)
                change()
                rows = self.outcome(self.execute(name, directory))
                self.assertEqual(rows[0], ("retained", code))
                self.assertEqual(rows[2], ("retained", code) if count == 3 else DONE)
                self.assertEqual(rows[1], ("retained", code if count == 3 else "worktree_retained"))
                self.assertEqual(self.left()[:2], [True, True])

    def test_an_operation_binds_only_the_copies_that_its_rows_show(self):
        (self.main / ".git/info/exclude").write_text("*.log\n")
        for root in (self.main, self.path):
            (root / "old.log").write_text("same")
        self.assertEqual(self.record(self.operation(flags("remoteBranch")))["ignored"], {"copies": [], "unknown": []})
        (self.path / "scratch").touch()
        answer = self.prepare()
        self.assertEqual([(row["disposition"], row["reason"]) for row in answer["rows"]],
                         [("conditional", "untracked_changes")] * 3)
        self.assertEqual(answer["rows"][0]["inventory"]["copies"], ["old.log"])
        self.assertEqual(self.record(answer["operationId"])["ignored"], answer["rows"][0]["inventory"])
        (self.path / "scratch").unlink()
        self.assertEqual(self.outcome(self.execute(self.audit(answer["operationId"]))), [DONE] * 3)

    def test_only_a_confirmed_plan_binds_the_absence_on_origin(self):
        self.git("update-ref", "-d", "refs/heads/feat/one", at=self.bare)
        name = self.operation()
        self.push("feat/one")
        self.assertEqual(self.outcome(self.execute(name)), [DONE] * 3)

    def test_a_worktree_that_is_gone_needs_no_evidence_of_its_use(self):
        def kinds():
            found = commands.collect(self.context, self.evidence_directory(), operation=name)
            return [row["kind"] for row in found["missing"]]
        name = self.operation()
        self.assertEqual(kinds(), ["active_children"])
        shutil.rmtree(self.path)
        self.assertEqual(kinds(), ["active_children"])      # its registration is left
        self.git("worktree", "prune")
        self.assertEqual(kinds(), [])

    def test_missing_evidence_is_counted_by_its_collection(self):
        name, directory = self.operation(), self.evidence_directory()
        for _again in range(2):
            answer = self.execute(name, directory)       # No collection, so nothing counts.
            self.assertEqual(answer["status"], "evidence_needed")
            self.assertEqual({row["status"] for row in answer["rows"]}, {"pending"})
        self.assertEqual(sorted(row["kind"] for row in answer["evidenceNeeded"]),
                         ["active_children", "target_pr_base", "target_pr_head", "thread"])
        commands.collect(self.context, directory, operation=name)
        for _again in range(2):
            answer = self.execute(name, directory)
            self.assertEqual([row["kind"] for row in answer["evidenceNeeded"]], ["active_children"])
        second = self.evidence_directory()
        commands.collect(self.context, second, operation=name)
        self.assertEqual(self.outcome(self.execute(name, second)), [("retained", "evidence_unreadable")] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_late_evidence_continues_the_operation(self):
        name, directory = self.operation(), self.evidence_directory()
        commands.collect(self.context, directory, operation=name)
        self.assertEqual(self.execute(name, directory)["status"], "evidence_needed")
        self.assertEqual(self.outcome(self.execute(name)), [DONE] * 3)

    def test_another_thread_or_process_keeps_everything(self):
        self.thread("other")
        name = self.operation()
        rows = self.execute(name, self.usable(name, "other"))
        self.assertEqual(self.outcome(rows), [("retained", "worktree_in_use")] * 3)
        self.assertIn("other", rows["rows"][0]["detail"])
        (self.threads / "other.json").unlink()
        name = self.operation(flags("remoteBranch"))
        with patch.object(usage, "_inside", return_value=[SimpleNamespace(pid=7, program="node")]):
            rows = self.execute(name)
        self.assertEqual(rows["rows"][2]["detail"], "7 node")
        with patch.object(usage, "_inside", side_effect=probe.Unverifiable("x")), \
                patch.object(probe, "processes", side_effect=probe.Unverifiable("x")):
            self.assertEqual(self.outcome(self.execute(self.operation())), [("retained", "evidence_unreadable")] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_the_invoking_thread_has_to_work_in_the_worktree(self):
        self.thread(THREAD, worktreePath=str(self.main))
        self.assertEqual(self.outcome(self.execute(self.operation())), [("retained", "ownership_unproven")] * 3)

    def test_the_workflow_has_to_be_cleaned_up(self):
        for stage, expected in (("completed", ("retained", "cleanup_unfinished")), ("cleaned-up", DONE)):
            with self.subTest(stage), patch.object(gitfacts, "workflow_state", return_value={
                    "stage": stage, "taskMeta": {"targetBranch": "main"}, "ownership": {
                        kind: [] for kind in gitfacts.OWNED_KINDS}}), patch.object(gitfacts, "stage_gate", return_value=[]):
                self.assertEqual(self.outcome(self.execute(self.operation())), [expected] * 3)

    def test_targets_that_are_gone_before(self):
        name = self.operation()
        directory = self.usable(name)
        self.git("worktree", "remove", self.path)
        self.git("update-ref", "-d", "refs/heads/feat/one", at=self.bare)
        self.assertEqual(self.outcome(self.execute(name, directory)), [
            ("skipped", "already_absent"), ("retained", "cleanup_unfinished"), ("skipped", "already_absent")])
        self.assertEqual(self.left(), [False, True, False])

    def test_a_shared_reason_keeps_only_what_is_there(self):
        """Nothing is retained on origin when it has no such branch."""
        for is_absent in (True, False):
            with self.subTest(is_absent=is_absent):
                self.setUp()
                name = self.operation()
                directory = self.usable(name)
                (self.path / "new").touch()
                if is_absent:
                    self.git("update-ref", "-d", "refs/heads/feat/one", at=self.bare)
                kept = ("retained", "untracked_changes")
                self.assertEqual(self.outcome(self.execute(name, directory)),
                                 [kept, kept, ("skipped", "already_absent") if is_absent else kept])
                self.assertEqual(self.left(), [True, True, not is_absent])

    def test_a_branch_that_goes_between_the_probes(self):
        """The latest answer of origin counts, whatever keeps the rest."""
        name = self.operation(flags("remoteBranch"))
        directory, real, seen = self.usable(name), remote.observe, []
        (self.path / "new").touch()

        def probe_origin(*args):
            if seen:
                self.git("update-ref", "-d", "refs/heads/feat/one", at=self.bare)
            seen.append(args)
            return real(*args)
        with patch.object(remote, "observe", probe_origin):
            self.assertEqual(self.outcome(self.execute(name, directory)), [NOT_SELECTED] * 2 + [("skipped", "already_absent")])
        self.assertEqual(len(seen), 2)

    def test_a_worktree_at_the_same_path_is_another_one(self):
        name = self.operation()
        directory = self.usable(name)
        self.git("worktree", "remove", self.path)
        self.git("worktree", "add", "-q", self.path, "feat/one")
        self.assertEqual(self.outcome(self.execute(name, directory)), [("retained", "confirmed_facts_changed")] * 3)

    def test_the_first_answer_counts_when_origin_refuses(self):
        (self.bare / "hooks").mkdir(exist_ok=True)
        hook = self.bare / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.assertEqual(self.outcome(self.execute(self.operation())), [DONE, DONE, ("retained", "remote_rejected")])

    def test_a_ref_that_becomes_symbolic_protects_its_target(self):
        """D8: the swap lies between the last check and Git."""
        real = mutations.run

        def swap(argv, **options):
            if "update-ref" in argv:
                self.git("branch", "keep", "feat/one")
                self.git("symbolic-ref", "refs/heads/feat/one", "refs/heads/keep")
            return real(argv, **options)
        with patch.object(mutations, "run", swap):
            self.execute(self.operation())
        self.assertEqual(self.git("rev-parse", "refs/heads/keep"), self.git("rev-parse", "main^2"))

    def test_origin_that_moves_after_its_observation_gets_no_push(self):
        """D8: the push would use the observed URL, and the change is found first."""
        name, real = self.operation(flags("remoteBranch")), usage.processes
        directory = self.usable(name)

        def change(*args, **options):
            self.git("remote", "set-url", "origin", "ssh://git@github.com/other/repo.git")
            return real(*args, **options)
        with patch.object(usage, "processes", change):
            rows = self.outcome(self.execute(name, directory))
        self.assertEqual(rows[2], ("retained", "confirmed_facts_changed"))
        self.assertEqual(self.left(), [True] * 3)

    def test_a_concurrent_push_wins(self):
        real = mutations.run

        def push(argv, **options):
            if "push" in argv:
                self.git("update-ref", "refs/heads/feat/one", "main", at=self.bare)
            return real(argv, **options)
        with patch.object(mutations, "run", push):
            rows = self.outcome(self.execute(self.operation(flags("remoteBranch"))))
        self.assertEqual(rows[2], ("retained", "remote_tip_moved"))

    def test_origin_moving_during_host_lookup_vetoes_local_targets(self):
        """C15: origin is re-probed after potentially slow host lookups before local mutations."""
        for label, chosen, pre_remove in (
                ("worktree-only", flags("worktree"), False),
                ("local-branch-recovery", flags("worktree", "localBranch"), True)):
            with self.subTest(label):
                self.setUp()
                name = self.operation(chosen)
                directory = self.usable(name)
                if pre_remove:
                    # Simulate recovery after worktree was already deleted by this operation.
                    record = self.context.book.read(name)
                    record["targets"][0].update(status="deleted", acknowledged=True, attribution="executor")
                    self.context.book.save(record)
                    self.git("worktree", "remove", self.path)
                real, moved = observe.live_thread, []

                def delayed(thread_name):
                    if not moved:
                        moved.append(thread_name)
                        time.sleep(0.06)
                        self.git("update-ref", "refs/heads/feat/one", "main", at=self.bare)
                    return real(thread_name)
                from cleanup_targets import execute as ct_execute
                with patch.object(ct_execute, "FRESH_SECONDS", 0.04), patch.object(observe, "live_thread", delayed):
                    rows = self.outcome(self.execute(name, directory))
                if pre_remove:
                    self.assertEqual(rows[1], ("retained", "remote_tip_moved"))
                    self.assertTrue(self.left()[1])
                else:
                    self.assertEqual(rows[0], ("retained", "remote_tip_moved"))
                    self.assertTrue(self.left()[0])

    def test_same_folder_observe_loop_terminates_unreadable_prepare(self):
        """C16: repeating observe on one folder ends prepare with evidence_unreadable."""
        self.shim("gh", "exit 1")
        self.group(lead="silent")
        directory = self.evidence_directory()
        for _ in range(observe.TRIES):
            answer = commands.collect(self.context, directory, worktree=self.path, thread=THREAD, target="main")
            if not answer["missing"]:
                break
        self.assertEqual(answer["missing"], [])
        prepared = commands.prepare(self.context, self.path, THREAD,
                                    choice.saved(self.view("")["profiles"][choice.TASK], choice.TASK), directory, "main")
        self.assertEqual(prepared["status"], "prepared")
        self.assertEqual([(row["disposition"], row["reason"]) for row in prepared["rows"]],
                         [("keep", "evidence_unreadable")] * 3)


def late_group(repository, *_args, **_kwargs):
    """Stands for a check of the group records. Only records that are read after the start of the late group show it."""
    return "g/t" if "late" in claims.leads(repository) else None


class Coordinators(ExecutorFixture):
    """The standalone lane next to the active groups of the repository."""

    def assert_protected(self, reason, protect):
        """At the preparation, and in the run of an operation that is older than the group."""
        name = self.operation()
        protect()
        self.assertEqual(self.outcome(self.execute(name)), [("retained", reason)] * 3)
        answer = self.prepare()
        self.assertEqual([(row["disposition"], row["reason"]) for row in answer["rows"]], [("keep", reason)] * 3)
        self.assertEqual(self.outcome(self.execute(self.audit(answer["operationId"]))), [("retained", reason)] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def requested(self, **subject):
        """The subjects of the thread reads that this host leaves to the caller."""
        return [row["subject"] for row in commands.collect(self.context, self.evidence_directory(), **subject)["missing"]
                if row["kind"] == "thread"]

    def test_the_invoking_thread_leads_a_group(self):
        def protect():
            self.group(lead=THREAD)
            self.group("next", "silent")
            self.assertEqual(self.requested(worktree=self.path, thread=THREAD, target="main"), [])
        self.assert_protected("protected_checkout", protect)

    def test_another_idle_coordinator_works_in_the_worktree(self):
        real, seen = observe.live_thread, []

        def look(name):
            seen.append(name)
            return real(name)

        def protect():
            self.thread("lead", status="idle", activeRunId=None)
            self.group()
        with patch.object(observe, "live_thread", look):
            self.assert_protected("protected_checkout", protect)
        self.assertEqual(seen.count("lead"), 2)         # one for the checked target of each run

    def test_a_coordinator_that_comes_after_the_evidence(self):
        self.thread("lead", worktreePath=str(self.main))
        self.group()
        name = self.operation()
        directory = self.usable(name)
        self.thread("lead")
        self.assertEqual(self.outcome(self.execute(name, directory)), [("retained", "protected_checkout")] * 3)

    def test_coordinator_moving_during_slow_origin_probe_is_retained(self):
        """C6: an idle Coordinator attaching during a delayed origin probe still protects checkout and refs."""
        self.thread("lead", status="idle", activeRunId=None, worktreePath=str(self.main))
        self.group()
        name = self.operation()
        directory = self.usable(name)
        real_observe = remote.observe
        moved = []

        def slow_probe(*args, **kwargs):
            result = real_observe(*args, **kwargs)
            if not moved:
                time.sleep(0.08)
                self.thread("lead", status="idle", activeRunId=None, worktreePath=str(self.path))
                moved.append(True)
            return result

        from cleanup_targets import execute as ct_execute
        with patch.object(ct_execute, "FRESH_SECONDS", 0.04), patch.object(remote, "observe", slow_probe):
            rows = self.outcome(self.execute(name, directory))
        self.assertEqual(rows, [("retained", "protected_checkout")] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_freshness_matrix_covers_multi_lead_local_checks_and_slow_hosts(self):
        """C6/C15/C18: per-read freshness catches multi-lead and local-check races while allowing steady slow hosts."""
        from cleanup_targets import execute as ct_execute

        # 1. Two idle Coordinators: lead-a fast, lead-b slow (> FRESH_SECONDS); lead-a moves in during lead-b.
        self.setUp()
        self.thread("lead-a", status="idle", activeRunId=None, worktreePath=str(self.main))
        self.thread("lead-b", status="idle", activeRunId=None, worktreePath=str(self.main))
        self.group("feat/a", "lead-a")
        self.group("feat/b", "lead-b")
        name = self.operation()
        directory = self.usable(name)
        real_thread = observe.live_thread
        moved = []

        def slow_second_lead(thread_name):
            if thread_name == "lead-b" and not moved:
                time.sleep(0.08)
                self.thread("lead-a", status="idle", activeRunId=None, worktreePath=str(self.path))
                moved.append(True)
            return real_thread(thread_name)

        with patch.object(ct_execute, "FRESH_SECONDS", 0.04), patch.object(observe, "live_thread", slow_second_lead):
            rows = self.outcome(self.execute(name, directory))
        self.assertEqual(rows, [("retained", "protected_checkout")] * 3)
        self.assertEqual(self.left(), [True] * 3)

        # 2. Slow process scan during which origin moves or Coordinator attaches -> Phase 2 catches it directly.
        for label, mutate, expected in (
                ("origin-moves-in-process-scan",
                 lambda: self.git("update-ref", "refs/heads/feat/one", "main", at=self.bare),
                 "remote_tip_moved"),
                ("coordinator-moves-in-process-scan",
                 lambda: self.thread("lead", status="idle", activeRunId=None, worktreePath=str(self.path)),
                 "protected_checkout")):
            with self.subTest(label):
                self.setUp()
                self.thread("lead", status="idle", activeRunId=None, worktreePath=str(self.main))
                self.group()
                name = self.operation(flags("worktree"))
                directory = self.usable(name)
                real_procs = usage.processes

                def slow_procs(*args, **kwargs):
                    mutate()
                    return real_procs(*args, **kwargs)

                with patch.object(usage, "processes", slow_procs):
                    rows = self.outcome(self.execute(name, directory))
                self.assertEqual(rows[0], ("retained", expected))
                self.assertTrue(self.left()[0])

        # 3. Steadily slow host (> FRESH_SECONDS on both origin and two Coordinators concurrently) still deletes.
        self.setUp()
        self.thread("lead-a", status="idle", activeRunId=None, worktreePath=str(self.main))
        self.thread("lead-b", status="idle", activeRunId=None, worktreePath=str(self.main))
        self.group("feat/a", "lead-a")
        self.group("feat/b", "lead-b")
        name = self.operation(flags("worktree"))
        directory = self.usable(name)
        real_observe, real_thread = remote.observe, observe.live_thread

        def steady_probe(*args, **kwargs):
            time.sleep(0.6)
            return real_observe(*args, **kwargs)

        def steady_thread(thread_name):
            if thread_name.startswith("lead-"):
                time.sleep(0.6)
            return real_thread(thread_name)

        with (patch.object(ct_execute, "FRESH_SECONDS", 0.4),
              patch.object(remote, "observe", steady_probe),
              patch.object(observe, "live_thread", steady_thread),
              patch.object(usage, "processes", return_value=[])):
            rows = self.outcome(self.execute(name, directory))
        self.assertEqual(rows[0], DONE)
        self.assertFalse(self.left()[0])

        # 4. Persistent skew leaves operation open (retryable busy) so a later fast run finishes cleanly.
        self.setUp()
        self.thread("lead-a", status="idle", activeRunId=None, worktreePath=str(self.main))
        self.thread("lead-b", status="idle", activeRunId=None, worktreePath=str(self.main))
        self.group("feat/a", "lead-a")
        self.group("feat/b", "lead-b")
        name = self.operation(flags("worktree"))
        directory = self.usable(name)
        real_thread = observe.live_thread

        def skewed_thread(thread_name):
            if thread_name == "lead-b":
                time.sleep(0.08)
            return real_thread(thread_name)

        with patch.object(ct_execute, "FRESH_SECONDS", 0.04), patch.object(observe, "live_thread", skewed_thread):
            first = self.execute(name, directory)
        self.assertEqual((first["status"], first["reason"]), ("busy", "observations_aged"))
        self.assertEqual(first["rows"][0]["status"], "pending")
        self.assertTrue(self.left()[0])
        # Once host timing stabilizes, resuming the exact same operation deletes cleanly.
        second = self.execute(name, directory)
        self.assertEqual(self.outcome(second)[0], DONE)
        self.assertFalse(self.left()[0])

    def test_local_prerequisites_revalidated_after_observation_wave(self):
        """C19: resources, workflow state, and active processes opening during remote.observe veto deletion."""
        for label, expected in (
                ("resource-opens-during-observe", "resource_open"),
                ("workflow-resumes-during-observe", "cleanup_unfinished"),
                ("process-enters-during-observe", "worktree_in_use")):
            with self.subTest(label):
                self.setUp()
                name = self.operation()
                directory = self.usable(name)
                real_observe = remote.observe
                real_resources = local.registered_resources
                real_workflow = gitfacts.workflow_state
                real_processes = usage.processes
                triggered = []

                def trigger_on_observe(*args, **kwargs):
                    triggered.append(True)
                    return real_observe(*args, **kwargs)

                def resources_check(*args, **kwargs):
                    if label == "resource-opens-during-observe" and triggered:
                        return ["port 3000"]
                    return real_resources(*args, **kwargs)

                def workflow_check(*args, **kwargs):
                    if label == "workflow-resumes-during-observe" and triggered:
                        return {"stage": "stage2-implementing",
                                "ownership": {kind: [] for kind in gitfacts.OWNED_KINDS}}
                    return real_workflow(*args, **kwargs)

                def processes_check(*args, **kwargs):
                    if label == "process-enters-during-observe" and triggered:
                        return ["99999 sh"]
                    return real_processes(*args, **kwargs)

                with (patch.object(remote, "observe", trigger_on_observe),
                      patch.object(local, "registered_resources", resources_check),
                      patch.object(gitfacts, "workflow_state", workflow_check),
                      patch.object(usage, "processes", processes_check)):
                    rows = self.outcome(self.execute(name, directory))
                self.assertEqual(rows, [("retained", expected)] * 3)
                self.assertEqual(self.left(), [True] * 3)

    def test_a_group_that_starts_after_the_evidence(self):
        """The run has read its evidence and the Coordinators before the group is there."""
        for label, lead, expected in (("another", "lead", "protected_checkout"), ("silent", "silent", "evidence_unreadable"),
                                      ("invoking", THREAD, "protected_checkout"), ("elsewhere", "far", None)):
            with self.subTest(label):
                self.setUp()
                self.thread("lead", status="idle", activeRunId=None)
                self.thread("far", worktreePath=str(self.main))
                name = self.operation()
                directory, load = self.usable(name), observe.load

                def late(*args):
                    facts = load(*args)
                    self.group(lead=lead)
                    return facts
                with patch.object(observe, "load", late):
                    rows = self.outcome(self.execute(name, directory))
                self.assertEqual(rows, [("retained", expected)] * 3 if expected else [DONE] * 3)
                self.assertEqual(self.left(), [bool(expected)] * 3)

    def test_a_folder_inside_of_the_worktree_counts(self):
        def protect():
            self.thread("lead", worktreePath=str(self.path / "sub"))
            self.group()
        self.assert_protected("protected_checkout", protect)

    def test_a_group_that_starts_during_the_reads_of_the_host(self):
        """The answer for the first Coordinator can take minutes."""
        for label, folder, expected in (("inside", self.path, "protected_checkout"), ("elsewhere", self.main, None)):
            with self.subTest(label):
                self.setUp()
                self.thread("first", worktreePath=str(self.main))
                self.thread("late", worktreePath=str(self.path if expected else self.main))
                self.group(lead="first")
                name = self.operation()
                directory, real = self.usable(name), observe.live_thread

                def look(thread):
                    if thread == "first" and "late" not in claims.leads(claims.load(self.main)):
                        self.group("next", "late")
                    return real(thread)
                with patch.object(observe, "live_thread", look):
                    rows = self.outcome(self.execute(name, directory))
                self.assertEqual(rows, [("retained", expected)] * 3 if expected else [DONE] * 3)

    def test_groups_that_never_stop_to_start_end_the_reads(self):
        """The last one has no answer, and that keeps everything."""
        self.thread("lead-0", worktreePath=str(self.main))
        self.group(lead="lead-0")
        name = self.operation(flags("worktree"))
        directory, real, seen = self.usable(name), observe.live_thread, []

        def look(thread):
            if thread.startswith("lead-"):
                seen.append(thread)
                self.thread(f"lead-{len(seen)}", worktreePath=str(self.main))
                self.group(f"next-{len(seen)}", f"lead-{len(seen)}")
            return real(thread)
        with patch.object(observe, "live_thread", look):
            answer = self.execute(name, directory)
        self.assertEqual(self.outcome(answer)[0], ("retained", "evidence_unreadable"))
        self.assertIn(f"lead-{claims.PASSES}", answer["rows"][0]["detail"])
        self.assertEqual(seen, [f"lead-{number}" for number in range(claims.PASSES)])

    def test_a_workflow_and_a_target_branch_that_come_during_the_reads(self):
        self.thread("lead", worktreePath=str(self.main))
        self.group()
        self.thread("late", worktreePath=str(self.main))
        real = observe.live_thread
        for check, reason in (("running", "owned_by_workflow"), ("integrating", "protected_branch")):
            with self.subTest(reason):
                name = self.operation()
                directory = self.usable(name)

                def look(thread):
                    if "late" not in claims.leads(claims.load(self.main)):
                        self.group("next", "late")
                    return real(thread)
                with patch.object(observe, "live_thread", look), patch.object(claims, check, late_group):
                    self.assertEqual(self.outcome(self.execute(name, directory)), [("retained", reason)] * 3)
                shutil.rmtree(self.main / ".git/t3-project-groups-v1")
                self.group()

    def test_a_coordinator_without_an_answer_keeps_everything(self):
        """The listing of the active threads does not show an idle one."""
        name = self.operation()
        self.group(lead="silent")
        self.assertEqual(self.requested(worktree=self.path, thread=THREAD, target="main"), ["silent"])
        self.assertEqual(self.requested(operation=name), ["silent"])
        answer = self.prepare()
        self.assertEqual((answer["status"], [row["subject"] for row in answer["evidenceNeeded"]]),
                         ("evidence_needed", ["silent"]))
        for _collection in range(2):
            directory = self.evidence_directory()
            commands.collect(self.context, directory, operation=name)
            self.host(directory, THREAD)
            commands.collect(self.context, directory, operation=name)
            answer = self.execute(name, directory)
        self.assertEqual(self.outcome(answer), [("retained", "evidence_unreadable")] * 3)
        self.assertIn("thread silent", answer["rows"][0]["detail"])
        answer = self.prepare(collections=observe.TRIES)
        self.assertEqual([(row["disposition"], row["reason"]) for row in answer["rows"]],
                         [("keep", "evidence_unreadable")] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_a_saved_answer_of_the_host_replaces_the_cli(self):
        for label, answer, expected in (
                ("deleted", {"_tag": "OrchestratorMcpFailure", "code": "thread_not_found"}, DONE),
                ("inside", json.loads((self.threads / f"{THREAD}.json").read_text().replace(THREAD, "silent")),
                 ("retained", "protected_checkout"))):
            with self.subTest(label):
                self.setUp()
                name = self.operation()
                self.group(lead="silent")
                directory = self.evidence_directory()
                commands.collect(self.context, directory, operation=name)
                self.host(directory, THREAD)
                request = evidence._thread(("local", "silent"))
                if label == "inside":
                    answer["thread"]["worktreePath"] = str(self.path)
                (directory / "raw" / f"{request['id']}.json").write_text(json.dumps(answer))
                self.assertEqual(commands.collect(self.context, directory, operation=name)["missing"], [])
                self.assertEqual(self.outcome(self.execute(name, directory)), [expected] * 3)

    def test_a_worktree_that_is_gone_needs_no_coordinator(self):
        self.group(lead="silent")
        name = self.prepare(collections=observe.TRIES)["operationId"]
        self.git("worktree", "remove", self.path)
        self.assertEqual(self.requested(operation=name), [])

    def test_the_branch_is_the_target_of_a_group(self):
        def protect():
            self.thread("lead", worktreePath=None)
            self.group("feat/one")
        self.assert_protected("protected_branch", protect)

    def test_a_closed_group_protects_nothing(self):
        self.thread("lead")
        self.group("feat/one", status="closed")
        self.group(lead=THREAD, status="closed")
        self.assertEqual(self.outcome(self.execute(self.operation())), [DONE] * 3)

    def test_a_coordinator_elsewhere_or_without_a_worktree_does_not_block(self):
        self.thread("lead", worktreePath=str(self.main))
        self.thread("idle", worktreePath=None)
        self.group()
        self.group("next", "idle")
        self.assertEqual(self.outcome(self.execute(self.operation())), [DONE] * 3)


class SettledCoordinators(settlement.SettlementTargets):
    """The settlement asks the same lookup, and only an answer protects there."""
    context, settled, show, usable, execute, outcome = (vars(settlement.SettlementExecution)[name] for name in (
        "context", "settled", "show", "usable", "execute", "outcome"))
    plan = settlement.Plans.plan

    def submit(self, gid, command, op, *, payload=None, **fields):
        if op == "task.settle":
            payload = {**payload, "cleanupTargets": self.payload(gid, payload["worktreePath"])}
        return super().submit(gid, command, op, payload=payload, **fields)

    def lead(self, folder):
        """Another active group. Without a folder the host gives no answer for its Coordinator."""
        self.git("branch", "next", "main")
        groups.bootstrap(self.repo, target_ref="refs/heads/next", lead_thread="another-lead", project="p",
                         inherit_prefs=False)
        if folder:
            (self.threads / "another-lead.json").write_text(json.dumps({"thread": {
                **self.host.read(settlement.LEAD)["thread"], "threadId": "another-lead", "worktreePath": str(folder)}}))

    def test_the_plan(self):
        gid = self.unit()
        path = self.member(gid)
        self.lead(None)
        for folder, reason in ((None, None), (self.repo, None), (path, "protected_checkout"),
                               (path / "sub", "protected_checkout")):
            with self.subTest(folder=folder):
                if folder:
                    self.git("branch", "-D", "next")
                    self.lead(folder)
                answer = self.plan(gid, self.saved())
                self.assertEqual([row["reason"] for row in answer["rows"]][:2], [reason] * 2, answer)

    def test_a_workflow_that_starts_during_the_reads_of_the_plan(self):
        gid = self.unit()
        self.member(gid)
        self.lead(self.repo)
        self.git("branch", "later", "main")
        real = observe.live_thread

        def look(name):
            groups.bootstrap(self.repo, target_ref="refs/heads/later", lead_thread="late", project="p", inherit_prefs=False)
            return real(name)
        with patch.object(observe, "live_thread", look), patch.object(claims, "running", late_group):
            self.assertEqual([row["reason"] for row in self.plan(gid, self.saved())["rows"]], ["owned_by_workflow"] * 3)

    def test_the_run_with_a_coordinator_inside(self):
        gid = self.settled()
        self.lead(self.path / "sub")
        self.assertEqual(self.outcome(self.execute(gid))[:2], [("retained", "protected_checkout")] * 2)
        self.assertTrue(self.path.exists())

    def test_the_run_with_the_own_coordinator_inside(self):
        """It can move into the worktree after the evidence."""
        gid = self.settled(flags("localBranch", "remoteBranch"))
        directory = self.usable(group=gid, command=settlement.CLEANUP)
        self.host.thread(settlement.LEAD)["worktreePath"] = str(self.path)
        self.show(settlement.LEAD)
        self.assertEqual(self.outcome(self.execute(gid, directory))[1], ("retained", "protected_checkout"))

    def test_replacement_worktree_after_settlement_admission_is_retained(self):
        """C14: re-adding the same path/branch/SHA after admission cannot be deleted under the old selection."""
        gid = self.settled(ALL)
        branch = self.git("branch", "--show-current", at=self.path)
        bare = self.tmp / "origin.git"
        self.git("init", "--bare", "-q", bare)
        self.git("remote", "add", "origin", bare)
        self.git("push", "-q", "origin", "main", branch)
        self.git("worktree", "remove", self.path)
        self.git("worktree", "add", "-q", self.path, branch)
        rows = self.outcome(self.execute(gid))
        self.assertEqual(rows, [("retained", "confirmed_facts_changed")] * 3)
        self.assertTrue(self.path.exists())
        self.assertTrue(local.has_ref(str(self.repo), branch))
        self.assertTrue(bool(self.git("ls-remote", "--heads", bare, branch)))

    def test_the_run_without_an_answer(self):
        gid = self.settled()
        self.lead(None)
        found = commands.collect(self.context, self.tmp / "asked", group=gid, command=settlement.CLEANUP)
        self.assertNotIn("another-lead", [row.get("subject") for row in found["missing"]])
        self.assertEqual(self.outcome(self.execute(gid))[:2], [DONE] * 2)


class Recovery(ExecutorFixture):
    """A run ends on each side of each record and each mutation, and the next one continues it."""

    def setUp(self):
        super().setUp()
        gone = subprocess.Popen(["true"])
        gone.wait()
        # The runs of this test share one process, so their owner is one that has ended.
        self.start(patch.object(journal, "own_identity", return_value={"pid": gone.pid, "start": "gone", "at": evidence.iso(
            evidence.now())}))

    def end_at(self, number, side):
        """A run that ends before or after its record with this number."""
        real, count = journal.Journal.save, iter(range(1, 1000))

        def save(book, record):
            is_last = next(count) == number
            if not (is_last and side == "before"):
                real(book, record)
            if is_last:
                raise Crash
        return patch.multiple(journal.Journal, save=save, release=lambda *_args: None)

    def check_every_end(self, chosen, numbers):
        for number in numbers:
            for side in ("before", "after"):
                with self.subTest(number=number, side=side):
                    label = f"r{number}{side}"
                    path = self.tree(label)
                    self.thread(THREAD, worktreePath=str(path))
                    name = self.operation(chosen, path=path)
                    directory = self.usable(name)
                    with self.end_at(number, side), self.assertRaises(Crash):
                        self.execute(name, directory)
                    answer = self.execute(name, directory)
                    self.assertEqual(self.left(path, f"feat/{label}"), [not chosen[target] for target in TARGETS], answer)
                    for row in answer["rows"]:
                        if chosen[row["target"]]:
                            self.assertIn((row["status"], row["reason"], row["attribution"]), (
                                ("deleted", None, "executor"), ("skipped", "already_absent", "unknown")))
                    self.assertEqual(self.record(name)["state"], "finished")

    # The records of one target: the attempt, the process, the success and the terminal row.
    def test_the_worktree(self):
        self.check_every_end(flags("worktree"), range(1, 5))

    def test_the_local_branch(self):
        self.check_every_end(flags("worktree", "localBranch"), range(5, 9))

    def test_the_remote_branch(self):
        # Two unselected targets have their rows first.
        self.check_every_end(flags("remoteBranch"), range(3, 7))

    def interrupted(self, target, change=lambda: None, *, done=False, chosen=None):
        """An operation with an open attempt for this target. `change` is what happened before the next run."""
        name = self.operation(chosen)
        directory = self.usable(name)
        record = self.record(name)
        for row in record["targets"]:
            if row["target"] == target:
                row.update(status="attempting", acknowledged=done)
                break
            row.update(status="deleted", attribution="executor", acknowledged=True)
        with self.context.store.lock("operations"):
            self.context.store.write("operations", name, record)
        change()
        return self.execute(name, directory)

    def test_the_reconciliation_table(self):
        def again():
            self.git("worktree", "remove", self.path)
            self.git("worktree", "add", "-q", self.path, "feat/one")

        for label, change, done, expected in (
                ("gone with a success", lambda: self.git("worktree", "remove", self.path), True, DONE),
                ("gone without one", lambda: self.git("worktree", "remove", self.path), False, ("skipped", "already_absent")),
                ("unchanged", lambda: None, False, DONE), ("added again", again, False, ("retained", "confirmed_facts_changed")),
                ("added again after a success", again, True, ("retained", "confirmed_facts_changed")),
                # Nothing tells these from a deletion by the user.
                ("a part of the files", (lambda: (self.path / "one.txt").unlink()), False, ("retained", "tracked_changes")),
                ("a staged deletion", lambda: self.git("rm", "-q", "one.txt", at=self.path), False,
                 ("retained", "tracked_changes")),
                ("only the registration", lambda: shutil.rmtree(self.path), False, ("retained", "removal_incomplete")),
                ("only a registration that Git does not list", lambda: (shutil.rmtree(self.path), self.forget_path()), True,
                 ("retained", "removal_incomplete")),
                ("no pointer", lambda: (self.path / ".git").unlink(), False, ("retained", "removal_incomplete"))):
            with self.subTest(label):
                self.setUp()
                rows = self.outcome(self.interrupted("worktree", change, done=done))
                self.assertEqual(rows[0], expected)
                self.assertEqual(rows[1:], {
                    "confirmed_facts_changed": [expected] * 2, "tracked_changes": [expected] * 2,
                    # Nothing says whose registration it is without a path, so it holds the branch like another checkout.
                    "removal_incomplete": [("retained", "branch_checked_out")] * 2 if "not list" in label else
                    [("retained", "worktree_retained"), DONE]}.get(expected[1], [DONE] * 2))
                if expected[1] == "tracked_changes":
                    self.assertEqual(self.left(), [True] * 3)

    def forget_path(self):
        """Git does not list a registration without a readable path, and it still holds its branch."""
        (self.main / ".git/worktrees/one/gitdir").write_text("")

    def test_a_folder_that_is_gone_before_the_first_attempt(self):
        """Its registration is there, so nobody can tell what was lost."""
        for is_listed in (True, False):
            with self.subTest(is_listed=is_listed):
                self.setUp()
                name = self.operation()
                directory = self.usable(name)
                shutil.rmtree(self.path)
                if not is_listed:
                    self.forget_path()
                self.assertEqual(self.outcome(self.execute(name, directory)), [
                    ("retained", "evidence_unreadable" if is_listed else "branch_checked_out")] * 3)
                self.assertTrue(self.git("for-each-ref", "refs/heads/feat/one"))
                self.assertTrue(self.git("for-each-ref", "refs/heads/feat/one", at=self.bare))

    def test_a_checkout_that_is_repaired_during_the_remote_probe(self):
        """The checks inside of the folder must not depend on what was there before a slow answer."""
        pointer, real, seen = self.path / ".git", remote.observe, []
        text = pointer.read_text()

        def probe_origin(*args):
            if not pointer.exists():
                seen.append(1)
                if len(seen) == 2:      # The first one looks only for the branch.
                    pointer.write_text(text)
                    (self.path / "new").write_text("work")
            return real(*args)
        with patch.object(remote, "observe", probe_origin):
            rows = self.outcome(self.interrupted("worktree", pointer.unlink, chosen=flags("worktree", "remoteBranch")))
        self.assertEqual(rows, [("retained", "removal_incomplete"), NOT_SELECTED, ("retained", "untracked_changes")])
        self.assertEqual(len(seen), 2)
        self.assertEqual(self.left(), [True] * 3)

    def test_the_rest_of_a_checkout_keeps_the_checks_that_need_no_folder(self):
        for label, code, patcher, change in (
                ("nothing", None, None, lambda: None),
                ("resource", "resource_open", patch.object(local, "registered_resources", return_value=["port"]), lambda: None),
                ("workflow", "owned_by_workflow", patch.object(claims, "running", return_value="g/t"), lambda: None),
                ("Coordinator", "protected_checkout", None, lambda: self.thread("lead"))):
            for rest in ("no pointer", "no folder"):
                with self.subTest(label, rest=rest):
                    self.setUp()
                    self.thread("lead", worktreePath=str(self.main))
                    self.group()

                    def spoil():
                        change()
                        (self.path / ".git").unlink() if rest == "no pointer" else shutil.rmtree(self.path)
                    with patcher or patch.object(self, "maxDiff", None):
                        rows = self.outcome(self.interrupted("worktree", spoil))
                    self.assertEqual(rows[0], ("retained", "removal_incomplete"))
                    self.assertEqual(rows[1:], [("retained", code)] * 2 if code else [("retained", "worktree_retained"), DONE])
                    self.assertEqual(bool(self.git("for-each-ref", "refs/heads/feat/one", at=self.bare)), bool(code))

    def test_an_unproven_pointer_is_no_partial_removal(self):
        """Only a missing one is. What the user has added since the attempt retains the ref on origin too."""
        pointer = self.path / ".git"

        def unreadable():
            pointer.chmod(0)
            self.addCleanup(lambda: pointer.exists() and pointer.chmod(0o600))

        cases = {"damaged": lambda: pointer.write_text("gitdir: "), "unlisted": self.forget_path,
                 "foreign": lambda: pointer.write_text(f"gitdir: {self.tmp}")}
        if os.geteuid():
            cases["unreadable"] = unreadable
        for label in ("damaged", "foreign", "unreadable"):
            if change := cases.get(label):
                cases[f"unlisted and {label}"] = lambda change=change: (self.forget_path(), change())
        for label, change in cases.items():
            for chosen in (ALL, flags("worktree", "remoteBranch")):
                with self.subTest(label, chosen=chosen):
                    self.setUp()
                    pointer = self.path / ".git"

                    def spoil():
                        (self.path / "new").write_text("work")
                        change()
                    rows = self.outcome(self.interrupted("worktree", spoil, chosen=chosen))
                    self.assertEqual(rows, [("retained", "foreign_repository" if chosen[name] else "not_selected")
                                            for name in TARGETS])
                    self.assertEqual((self.path / "new").read_text(), "work")
                    self.assertTrue(self.git("for-each-ref", "refs/heads/feat/one", at=self.bare))
                    self.assertTrue(self.git("for-each-ref", "refs/heads/feat/one"))

    def test_what_is_left_of_a_checkout(self):
        """Every combination of the folder, its pointer and the bound registration."""
        path, registrations, pointer = str(self.path), self.main / ".git/worktrees", self.path / ".git"
        bound, saved, text = local.registration_of(self.repository(), path), self.tmp / "saved", pointer.read_text()

        def left(identity=bound):
            return local.tree_left(self.repository(), path, identity)
        folders = {"complete": lambda: None, "no pointer": pointer.unlink, "damaged pointer": lambda: pointer.write_text("x"),
                   "missing": lambda: shutil.rmtree(self.path)}
        for folder, registration in product(folders, ("listed", "unlisted", "gone")):
            with self.subTest(folder=folder, registration=registration):
                folders[folder]()
                if registration == "unlisted":
                    self.forget_path()
                elif registration == "gone":
                    (registrations / "one").rename(saved)
                # Git ends the registration also when it could not delete the folder.
                rest = {"no pointer": "partial", "missing": "partial"} if registration != "gone" else {
                    "complete": "partial", "no pointer": "partial", "missing": "gone"}
                self.assertEqual(left(), rest.get(folder, "present"))
                if registration == "gone":
                    saved.rename(registrations / "one")
                (registrations / "one/gitdir").write_text(f"{pointer}\n")
                self.path.mkdir(exist_ok=True)
                pointer.write_text(text)
        shutil.rmtree(self.path)
        self.forget_path()
        self.assertEqual(left(None), "partial")                     # It can be the one that nobody has bound.
        (registrations / "one/commondir").unlink()
        self.assertEqual((left(), left("0" * 64)), ("partial",) * 2)    # It cannot be compared.
        shutil.rmtree(registrations / "one")
        self.assertEqual((left(), left(None)), ("gone",) * 2)

    def test_what_is_not_readable_is_no_removal(self):
        path, registrations = str(self.path), self.main / ".git/worktrees"
        bound = local.registration_of(self.repository(), path)
        if os.geteuid() == 0:
            self.skipTest("root can read everything")
        repository = self.repository()
        for folder in (self.path.parent, registrations):
            folder.chmod(0)
            try:
                self.assertEqual(local.tree_left(repository, path, bound), "present")
                self.assertTrue(folder != registrations or local.is_registered(repository.common, path, bound))
            finally:
                folder.chmod(0o755)

    def test_an_unreadable_group_can_protect_a_remaining_branch(self):
        def change():
            self.git("worktree", "remove", self.path)
            self.group()
            next((self.main / ".git/t3-project-groups-v1/groups").glob("*.json")).write_text("{")
        self.assertEqual(self.outcome(self.interrupted("localBranch", change))[1:], [("retained", "owned_by_workflow")] * 2)

    def test_no_preparation_replaces_a_recorded_partial_removal(self):
        """The branches of this operation are still to be decided."""
        name = self.operation()
        directory = self.usable(name)
        real = mutations.run

        def fail(argv, **options):
            if "remove" not in argv:
                return real(argv, **options)
            (self.path / ".git").unlink()
            return 255
        # The attempt, its answer and the terminal row of the worktree are written.
        with patch.object(mutations, "run", fail), self.end_at(3, "after"), self.assertRaises(Crash):
            self.execute(name, directory)
        row = self.record(name)["targets"][0]
        self.assertEqual((row["status"], row["reason"]), ("retained", "removal_incomplete"))
        answer = self.prepare()
        self.assertEqual((answer["status"], answer["reason"], answer["operationId"]), ("refused", "operation_open", name), answer)
        self.assertEqual(self.outcome(self.execute(name, directory)),
                         [("retained", "removal_incomplete"), ("retained", "worktree_retained"), DONE])

    def test_a_moved_branch_wins_over_an_open_attempt(self):
        def move():
            self.git("worktree", "remove", self.path)
            self.git("update-ref", "refs/heads/feat/one", "main")
        self.assertEqual(self.outcome(self.interrupted("localBranch", move))[1:], [("retained", "local_tip_moved")] * 2)

    def test_a_branch_that_exists_again_after_a_success(self):
        self.assertEqual(self.outcome(self.interrupted(
            "localBranch", lambda: self.git("worktree", "remove", self.path), done=True))[1:],
            [("retained", "confirmed_facts_changed")] * 2)

    def test_an_unwritable_attempt_changes_nothing(self):
        name = self.operation()
        directory = self.usable(name)
        write = journal.Journal.save

        def save(book, record):
            if any(row["status"] == "attempting" for row in record["targets"]):
                raise OSError
            write(book, record)
        with patch.object(journal.Journal, "save", save):
            answer = self.execute(name, directory)
        self.assertEqual(self.outcome(answer), [("retained", "evidence_unreadable")] * 3)
        self.assertEqual(self.left(), [True] * 3)


class Audits(ExecutorFixture):
    """Only the audit that is recorded for this operation proves that its task cleanup has ended."""

    def prepared(self, chosen=None):
        return self.prepare(chosen)["operationId"]

    def refusal(self, name, reason="audit_not_recorded"):
        return {"status": "refused", "operationId": name, "reason": reason}

    def file_state(self, text="{}"):
        file = Path(self.git("rev-parse", "--absolute-git-dir", at=self.path)) / "t3-workflow-state.json"
        file.write_text(text)
        return file

    def test_a_prepared_operation_deletes_nothing_before_its_audit(self):
        for chosen in (ALL, flags("remoteBranch")):
            with self.subTest(chosen=chosen):
                name = self.prepared(chosen)
                directory, before = self.usable(name), self.record(name)
                for _again in range(2):
                    self.assertEqual(self.execute(name, directory), self.refusal(name))
                self.assertEqual((self.record(name), self.left()), (before, [True] * 3))
        name = self.prepared()
        self.audit(name)
        self.assertEqual(self.outcome(self.execute(name)), [DONE] * 3)

    def staged(self, *stages):
        """The stage of the workflow at each look. The last one stays."""
        left = list(stages)

        def state(*_args):
            return {"stage": left.pop(0) if len(left) > 1 else left[0], "taskMeta": {"targetBranch": "main"},
                    "ownership": {kind: [] for kind in gitfacts.OWNED_KINDS}}
        return patch.multiple(gitfacts, workflow_state=state, stage_gate=lambda *_args: [])

    def test_the_stage_of_an_earlier_cleanup_is_no_audit(self):
        name = self.prepared()
        directory, before = self.usable(name), self.record(name)
        with self.staged("cleaned-up"):
            for _again in range(2):
                self.assertEqual(self.execute(name, directory), self.refusal(name))
            self.assertEqual((self.record(name), self.left()), (before, [True] * 3))
            self.audit(name)
            self.assertEqual(self.outcome(self.execute(name, directory)), [DONE] * 3)

    def test_another_stage_is_left_to_the_checks(self):
        """Also when it is `cleaned-up` behind the claim, before the first check reads it again."""
        for stages in (("completed",), ("completed", "cleaned-up")):
            with self.subTest(stages=stages):
                name = self.prepared()
                directory = self.usable(name)
                with self.staged(*stages):
                    self.assertEqual(self.outcome(self.execute(name, directory)), [("retained", "cleanup_unfinished")] * 3)
                self.assertEqual(self.left(), [True] * 3)

    def test_an_empty_choice_needs_no_audit(self):
        name = self.prepared(flags())
        self.assertEqual(self.outcome(self.execute(name, "/nonexistent")), [("retained", "not_selected")] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_the_record_is_durable_and_written_once(self):
        name = self.prepared()
        self.assertIsNone(self.record(name)["auditedAt"])
        self.audit(name)
        first = self.record(name)
        self.assertTrue(first["auditedAt"])
        self.audit(name)
        self.assertEqual(self.record(name), first)
        self.assertEqual(self.execute(name, self.evidence_directory())["status"], "evidence_needed")
        self.assertEqual(self.record(name)["auditedAt"], first["auditedAt"])

    def test_a_new_preparation_starts_without_it(self):
        old = self.audit(self.prepared())
        new = self.prepared()
        self.assertIsNone(self.record(new)["auditedAt"])
        self.assertEqual(commands.audited(self.context, old), self.refusal(old, "operation_unknown"))
        self.assertEqual(self.context.store.names("operations"), [new])
        self.assertEqual(self.execute(new), self.refusal(new))

    def test_a_preparation_during_the_start_of_a_run(self):
        """The decision is made for the record under the claim, not for the one that the run has read."""
        name, real = self.audit(self.prepared()), journal.Journal.claim
        directory = self.usable(name)

        def claim(book, record, admit):
            with self.context.store.lock("operations"):
                self.context.store.write("operations", name, {**self.record(name), "auditedAt": None})
            return real(book, record, admit)
        with patch.object(journal.Journal, "claim", claim):
            self.assertEqual(self.execute(name, directory), self.refusal(name))
        self.assertEqual(self.left(), [True] * 3)

    def test_an_unreadable_state_is_not_a_missing_one(self):
        name = self.prepared()
        directory = self.usable(name)
        self.file_state("{")
        self.assertEqual(self.outcome(self.execute(name, directory)), [("retained", "evidence_unreadable")] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_a_state_that_disappears_during_the_run(self):
        name, real = self.prepared(), journal.Journal.claim
        directory, file = self.usable(name), self.file_state()

        def claim(book, record, admit):
            found = real(book, record, admit)
            file.unlink()
            return found
        with patch.object(journal.Journal, "claim", claim):
            self.assertEqual(self.outcome(self.execute(name, directory)), [("retained", "cleanup_unfinished")] * 3)
        self.assertEqual(self.left(), [True] * 3)

    def test_what_cannot_be_audited(self):
        def audited(name):
            return commands.audited(self.context, name)
        self.assertEqual(audited("ct-none"), self.refusal("ct-none", "operation_unknown"))
        self.assertEqual(self.context.store.names("operations"), [])
        name = self.prepared()
        for entry, reason in (("settlement", "command_unknown"), ("retirement", "retirement_operation")):
            other = {**self.record(name), "operationId": f"ct-{entry}", "entry": entry,
                     "binding": {"groupId": "g", "commandId": "c"}}
            with self.context.store.lock("operations"):
                self.context.store.write("operations", f"ct-{entry}", other)
            self.assertEqual(audited(f"ct-{entry}"), self.refusal(f"ct-{entry}", reason))
            (self.context.store.root / f"operations/ct-{entry}.json").unlink()
        self.git("worktree", "remove", self.path)
        self.assertEqual(audited(name), self.refusal(name, "subject_unknown"))
        self.git("worktree", "add", "-q", self.path, "feat/one")        # another registration
        self.assertEqual(audited(name), self.refusal(name, "subject_unknown"))
        self.assertIsNone(self.record(name)["auditedAt"])
        self.assertEqual(self.outcome(self.execute(name)), [("retained", "confirmed_facts_changed")] * 3)
        self.assertEqual(audited(name), self.refusal(name, "operation_unknown"))
        path = self.context.store.root / f"operations/{name}.json"
        path.write_text("{")
        self.assertEqual(audited(name), self.refusal(name, "operation_damaged"))
        self.assertEqual(path.read_text(), "{")

    def test_a_running_operation_is_not_changed(self):
        name = self.prepared()
        proc = subprocess.Popen(["sleep", "60"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        with self.context.store.lock("operations"):
            self.context.store.write("operations", name, {**self.record(name), "owner": journal.identity_of(proc.pid)})
        before = self.record(name)
        self.assertEqual(commands.audited(self.context, name),
                         {"status": "busy", "operationId": name, "reason": "operation_running"})
        self.assertEqual(self.record(name), before)

    def test_the_script_works_inside_and_outside_of_the_worktree(self):
        for folder in (self.path, self.main):
            name = self.prepared()
            directory = self.usable(name)
            for command, expected in (("resume", self.refusal(name)), ("run", self.refusal(name)),
                                      ("audited", {"status": "audited", "operationId": name})):
                options = () if command == "audited" else ("--evidence", str(directory))
                proc = subprocess.run(["python3", "-B", str(commands.SCRIPT), command, "--operation", name, *options],
                                      cwd=folder if command == "audited" else self.main, capture_output=True, text=True,
                                      env=self.caller)
                self.assertEqual((proc.returncode, json.loads(proc.stdout)), (0, expected), proc.stderr)
        self.assertEqual(self.outcome(self.execute(name)), [DONE] * 3)


class ClaimedOperations(ExecutorFixture):
    def claim(self, name, **fields):
        with self.context.store.lock("operations"):
            self.context.store.write("operations", name, {**self.record(name), **fields})

    def alive(self, **options):
        proc = subprocess.Popen(["sleep", "60"], **options)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc, journal.identity_of(proc.pid)

    def test_a_living_owner_or_git_process_blocks(self):
        name = self.operation()
        directory = self.usable(name)
        proc, owner = self.alive()
        self.claim(name, owner=owner)
        self.assertEqual(self.execute(name, directory), {"status": "busy", "operationId": name, "reason": "operation_running"})
        self.assertEqual(self.prepare()["reason"], "operation_open")
        proc.kill()                                     # A zombie has ended too.
        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        child, identity = self.alive(start_new_session=True)
        self.claim(name, owner=owner, child=identity)
        self.assertEqual(self.execute(name, directory)["reason"], "operation_running")
        child.kill()
        child.wait()
        self.assertEqual(self.outcome(self.execute(name, directory)), [DONE] * 3)

    def test_a_reused_process_id_is_another_process(self):
        name = self.operation()
        _proc, owner = self.alive()
        self.claim(name, owner={**owner, "start": owner["start"] + "0"})
        self.assertEqual(self.outcome(self.execute(name)), [DONE] * 3)

    def test_an_unknown_owner_keeps_the_claim(self):
        name = self.operation()
        _proc, owner = self.alive()
        self.claim(name, owner={**owner, "start": None})
        self.assertEqual(self.execute(name)["reason"], "liveness_unknown")

    def test_operations_on_the_same_worktree_do_not_overlap(self):
        name = self.operation()
        directory = self.usable(name)
        other = {**self.record(name), "operationId": "ct-other", "owner": self.alive()[1], "entry": "retirement"}
        with self.context.store.lock("operations"):
            self.context.store.write("operations", "ct-other", other)
        self.assertEqual(self.execute(name, directory)["reason"], "overlapping_operation")
        path = self.context.store.root / "operations/ct-other.json"
        path.write_text("{")
        self.assertEqual(self.execute(name, directory)["reason"], "liveness_unknown")
        path.unlink()
        self.assertEqual(self.outcome(self.execute(name, directory)), [DONE] * 3)

    def test_a_new_preparation_replaces_only_an_untouched_operation(self):
        first, second = self.operation(), self.operation()
        self.assertEqual(self.execute(first, self.evidence_directory()),
                         {"status": "refused", "operationId": first, "reason": "operation_unknown"})
        record = self.record(second)
        record["targets"][0].update(status="attempting", acknowledged=False)
        self.claim(second, targets=record["targets"])
        answer = self.prepare()
        self.assertEqual((answer["reason"], answer["operationId"]), ("operation_open", second))

    def test_a_replaced_operation_is_not_created_again(self):
        """An old run has read its operation, and the user then selects nothing."""
        name, new, real = self.operation(), [], journal.Journal.claim
        directory = self.usable(name)

        def claim(book, record, admit):
            new.append(self.operation(flags()))
            return real(book, record, admit)
        with patch.object(journal.Journal, "claim", claim):
            answer = self.execute(name, directory)
        self.assertEqual(answer, {"status": "refused", "operationId": name, "reason": "operation_unknown"})
        self.assertEqual(self.context.store.names("operations"), new)
        self.assertEqual(self.left(), [True] * 3)

    def test_a_damaged_operation_is_refused(self):
        name = self.operation()
        path = self.context.store.root / f"operations/{name}.json"
        path.write_text(path.read_text().replace('"open"', '"finished"'))
        self.assertEqual(self.execute(name, self.evidence_directory())["reason"], "operation_damaged")

    def test_the_operation_id_depends_on_every_part_of_its_key(self):
        keys = [("settlement", "g", "c", "d"), ("settlement", "g", "c", "e"), ("standalone", "g", "c", "d")]
        self.assertEqual(len({journal.operation_id(*key) for key in keys}), 3)
        self.assertRegex(journal.operation_id(*keys[0]), "^ct-[0-9a-f]{32}$")


class ProgramEnds(ExecutorFixture):
    """The real script, with a Git that ends it. `ssh` and `gh` are the stubs of the fixture."""

    def setUp(self):
        super().setUp()
        git = shutil.which("git")
        self.shim("git", f'''case "$*" in "${{END_AT:-nothing}}"*) touch {self.tmp}/reached
[ "$END" = before ] && kill -9 $PPID && exit 1
{git} "$@"; code=$?; kill -9 $PPID; exit $code;; esac
exec {git} "$@"''')

    def script(self, *args, **environment):
        return subprocess.run(["python3", "-B", str(commands.SCRIPT), *map(str, args)], cwd=self.main, capture_output=True,
                              text=True, env={**self.caller, **environment})

    def test_a_killed_run_is_continued(self):
        for place, command in (("worktree", "worktree remove"), ("ref", "update-ref"), ("push", "push")):
            for end in ("before", "after"):
                with self.subTest(command=command, end=end):
                    path = self.tree(f"{place}{end}")
                    self.thread(THREAD, worktreePath=str(path))
                    name = self.operation(path=path)
                    directory = self.usable(name)
                    args = "run", "--operation", name, "--evidence", directory
                    first = self.script(*args, END_AT=f"-C {self.main} {command}", END=end)
                    self.assertEqual((first.returncode, first.stdout), (-9, ""), first.stderr)
                    second = self.script(*args)
                    self.assertEqual(second.returncode, 0, second.stderr)
                    self.assertEqual({row["status"] for row in json.loads(second.stdout)["rows"]} - {"skipped"}, {"deleted"})
                    self.assertEqual(self.left(path, f"feat/{place}{end}"), [False] * 3)

    def test_the_gate_opens_only_for_a_registered_process(self):
        with self.assertRaises(OSError):
            mutations.run(["touch", str(self.tmp / "ran")], register=lambda _child: (_ for _ in ()).throw(OSError()))
        self.assertFalse((self.tmp / "ran").exists())
        seen = []
        self.assertEqual(mutations.run(["touch", str(self.tmp / "ran")], register=seen.append), 0)
        self.assertTrue((self.tmp / "ran").exists() and seen[0]["start"])
        self.assertIsNone(mutations.run(["sleep", "60"], register=seen.append, seconds=0.2))

    def test_a_run_from_inside_the_target_is_refused(self):
        name = self.operation()
        proc = subprocess.run(["python3", "-B", str(commands.SCRIPT), "resume", "--operation", name, "--evidence", "/x"],
                              cwd=self.path, capture_output=True, text=True, env=self.caller)
        self.assertEqual(json.loads(proc.stdout), {"status": "refused", "operationId": name, "reason": "inside_target"})

    def test_only_the_ancestors_of_the_run_may_work_in_the_target(self):
        """D14: a sibling below the same shell counts, because nothing says to whom it belongs."""
        for sibling, expected in (("sleep 60 & helper=$!", ("retained", "worktree_in_use")), ("helper=", DONE)):
            with self.subTest(sibling=sibling):
                name = self.operation()
                command = shlex.join(["python3", "-B", str(commands.SCRIPT), "run", "--operation", name, "--evidence",
                                      str(self.usable(name))])
                proc = subprocess.run(["sh", "-c", f"{sibling}; (cd {self.main} && {command}); [ -z $helper ] || kill $helper"],
                                      cwd=self.path, stdout=subprocess.PIPE, env=self.caller, text=True)
                answer = json.loads(proc.stdout)
                self.assertEqual(self.outcome(answer), [expected] * 3)
                if expected != DONE:
                    self.assertRegex(answer["rows"][0]["detail"], r"^\d+ sleep$")

    def test_usage_errors_and_unexpected_ones(self):
        self.assertEqual(self.script("run", "--evidence", "/x").returncode, 2)
        self.assertEqual(self.script("prompt", "--thread", "t", "--workflow", "taskCleanup", "--retirement").returncode, 2)
        proc = subprocess.run(["python3", "-B", str(commands.SCRIPT), "resume", "--operation", "x", "--evidence", "/x"],
                              cwd=self.tmp, capture_output=True, text=True, env=self.caller)
        self.assertEqual((proc.returncode, proc.stdout, len(proc.stderr.splitlines())), (1, "", 1))


if __name__ == "__main__":
    unittest.main()
