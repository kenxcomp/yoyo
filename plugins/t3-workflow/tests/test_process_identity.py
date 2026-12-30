"""Verify process identity and the boundary around destructive signals."""
import os
import re
import signal
import sys
import threading
import unittest

import stale_run_support as support
from policy import process_identity as identity, stale_run, test_gate


class ObservedSystem(identity.System):
    def __init__(self, own_pid, group, *, runner=None):
        self.caller = own_pid
        self.group = group
        self.runner = runner
        self.uid = os.getuid()
        self.rows = {
            own_pid: identity.Process(1, own_pid, self.uid, "S"),
            group: identity.Process(1, group, self.uid, "S"),
        }
        if runner is not None:
            self.rows[runner] = identity.Process(1, runner, self.uid, "S")
        self.starts = {pid: f"fixture:{pid}" for pid in self.rows}
        self.sessions = {pid: pid for pid in self.rows}
        self.signals = []

    def own_pid(self):
        return self.caller

    def own_pgid(self):
        return self.caller

    def remove(self, pid):
        for table in (self.rows, self.starts, self.sessions):
            table.pop(pid, None)

    def own_uid(self):
        return self.uid

    def snapshot(self, timeout=None):
        return self.rows

    def session(self, pid):
        return self.sessions.get(pid)

    def start_and_group(self, pid):
        return (self.start_identity(pid), self.rows[pid].pgid) if pid in self.rows else None

    def start_identity(self, pid):
        return self.starts.get(pid)

    def start_time(self, value):
        return 30 if value in self.starts.values() else None

    def boot_time(self):
        return 1

    def killpg(self, pgid, signum):
        self.signals.append((pgid, signum))


class Identity(support.GateFixture, unittest.TestCase):
    def test_own_process_identity_is_exact_and_survives_exec(self):
        program = (
            "import os, sys; from policy.process_identity import SYSTEM; "
            "print(SYSTEM.start_identity(os.getpid()), flush=True); "
            "os.execv(sys.executable, [sys.executable, '-B', '-c', "
            "'import os; from policy.process_identity import SYSTEM; "
            "print(SYSTEM.start_identity(os.getpid()))'])"
        )
        self.env["PYTHONPATH"] = str(support.ROOT)
        runner = self.start([sys.executable, "-B", "-c", program], session=True)
        out, err = runner.communicate(timeout=10)
        self.assertEqual(runner.returncode, 0, err)
        before, after = out.splitlines()
        pattern = (r"darwin-bsdinfo:\d+\.\d{6}" if sys.platform == "darwin" else
                   r"linux-proc:[0-9a-f-]{36}:\d+")
        self.assertRegex(before, re.compile(pattern + r"\Z"))
        self.assertEqual(before, after)

    def claim(self, group):
        with support.host_environment(self):
            test_gate.claim_active_run(self.host_wt, command="echo suite-red", tier="task-full",
                                       suite_key="fixture", pgid=group)
        return support.read_gate(self.host_wt)["activeRun"]

    def test_claim_records_the_identities_of_its_own_child_only(self):
        for own_child in (True, False):
            with self.subTest(own_child=own_child):
                support.seed_gate(self.host_wt, activeRun=None)
                self.ok(self.override())
                if own_child:
                    child = self.start([sys.executable, "-B", "-c", "import signal; signal.pause()"], session=True)
                    state = self.claim(child.pid)
                    self.assertTrue(state.get("runnerStart"))
                    self.assertTrue(state.get("groupStart"))
                else:
                    holder = self.start([sys.executable, "-B", "-c",
                        "import os, subprocess, sys; p=subprocess.Popen(['sleep','12'], start_new_session=True); "
                        "print(p.pid, flush=True); sys.stdin.read(); p.wait()"], session=True)
                    group = int(holder.stdout.readline())
                    self.addCleanup(self.stop_foreign, group)
                    state = self.claim(group)
                    self.assertFalse(state.get("groupStart"))
                    with support.host_environment(self):
                        result = stale_run.cancel_run(self.host_wt, state["runId"], "operator-abort")
                    self.assertEqual(result["status"], "retained")
                    os.kill(group, 0)

    @staticmethod
    def stop_foreign(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_direct_child_is_still_ended_by_abort_kill(self):
        self.ok(self.override())
        runner = self.start([sys.executable, "-B", support.existing.TG_CLI, "run", "--", "sleep", "12"])
        thread = threading.Thread(target=runner.wait, kwargs={"timeout": 14})
        thread.start()
        self.addCleanup(thread.join, 14)
        self.wait_for(lambda: (support.read_gate(self.host_wt).get("activeRun") or {}).get("pgid"))
        self.ok(self.tg("abort-run", "--kill"))
        self.assertIsNone(support.read_gate(self.host_wt)["activeRun"])
        runner.wait(timeout=10)
        self.assertIsNotNone(runner.poll())


class Proof(support.GateFixture, unittest.TestCase):
    def scenario(self):
        system = ObservedSystem(100, 200, runner=300)
        run = dict(pid=300, pgid=200, runnerStart="fixture:300", groupStart="fixture:200",
                   startedAt="1970-01-01T00:00:40Z")
        return system, run

    def test_every_failed_proof_sends_no_signal(self):
        cases = ("zero", "one", "reused", "uid", "self", "ancestor", "same-session",
                 "legacy", "unreadable", "leaderless")
        for case in cases:
            with self.subTest(case=case):
                system, run = self.scenario()
                if case in ("zero", "one"):
                    run["pgid"] = 0 if case == "zero" else 1
                elif case == "reused":
                    system.starts[200] = "different"
                elif case == "uid":
                    system.rows[200] = system.rows[200]._replace(uid=system.uid + 1)
                elif case == "self":
                    system.rows[100] = system.rows[100]._replace(pgid=200)
                elif case == "ancestor":
                    system.rows[100] = system.rows[100]._replace(ppid=200)
                elif case == "same-session":
                    system.sessions[100] = 200
                elif case == "legacy":
                    run.pop("groupStart")
                elif case == "unreadable":
                    system.rows = None
                else:
                    system.remove(200)
                    system.rows[201] = identity.Process(1, 200, system.uid, "S")
                identity.signal_group(run, signal.SIGTERM, system=system)
                self.assertEqual(system.signals, [], "A failed proof must send no destructive signal")
        system, run = self.scenario()
        identity.signal_group(run, signal.SIGTERM, system=system)
        self.assertEqual(system.signals, [(200, signal.SIGTERM)], "Positive control must reach the signal seam")
        system.starts[200] = "changed before escalation"
        identity.signal_group(run, signal.SIGKILL, system=system)
        self.assertEqual(system.signals, [(200, signal.SIGTERM)])

    def test_leader_and_member_rules(self):
        system, run = self.scenario()
        system.rows[201] = identity.Process(200, 200, system.uid, "S")
        system.starts[201] = "fixture:201"
        system.sessions[201] = 200
        proof = identity.observe(run, system=system)
        self.assertEqual(proof.status, identity.OWNED_LIVE)
        system.remove(200)
        self.assertEqual(identity.observe(run, system=system).status, identity.UNKNOWN)
        self.assertEqual(identity.observe(run, members=proof.members, system=system).status, identity.OWNED_LIVE)
        system.rows[201] = system.rows[201]._replace(stat="Z")
        self.assertNotEqual(identity.observe(run, members=proof.members, system=system).status, identity.OWNED_LIVE)

    def test_reused_and_legacy_records(self):
        with self.subTest(case="recorded identities"):
            self.check_recorded_identities()
        self.check_legacy_timestamps()

    def check_recorded_identities(self):
        system, run = self.scenario()
        for pid in (200, 300):
            system.starts[pid] = f"reused:{pid}"
        result = identity.observe(run, system=system)
        self.assertEqual(result.status, identity.PROVEN_GONE)
        self.assertTrue(result.reused)
        run.pop("groupStart")
        self.assertEqual(identity.observe(run, system=system).status, identity.UNKNOWN)
        self.assertFalse(system.signals)

    def check_legacy_timestamps(self):
        for case, expected in (("later-runner", identity.PROVEN_GONE), ("equal-second", identity.UNKNOWN),
                               ("later-boot", identity.PROVEN_GONE)):
            with self.subTest(case=case):
                system, run = self.scenario()
                run.pop("runnerStart")
                run.pop("groupStart")
                run["startedAt"] = "1970-01-01T00:00:30Z"
                if case == "later-boot":
                    system.boot_time = lambda: 31
                else:
                    system.remove(200)
                    if case == "later-runner":
                        system.start_time = lambda _identity: 31
                result = identity.signal_group(run, signal.SIGTERM, system=system)
                self.assertEqual(result.status, expected)
                self.assertEqual(system.signals, [])
                if case == "later-runner":
                    self.assertTrue(result.reused)

    def test_reused_record_is_kept_by_triggers_and_cleared_by_abort(self):
        self.ok(self.override())
        foreign = self.start(["sleep", "12"], session=True)
        with support.host_environment(self):
            test_gate.claim_active_run(self.host_wt, command="echo suite-red", tier="task-full", suite_key="fixture")
        run = support.read_gate(self.host_wt)["activeRun"]
        support.seed_gate(self.host_wt, activeRun=dict(run, pid=foreign.pid, runnerStart="fixture:reused",
                                                     pgid=foreign.pid, groupStart="fixture:reused"))
        self.git("commit", "--allow-empty", "-m", "Supersede fixture")
        self.assertIn("RUN_ALREADY_IN_PROGRESS", self.unlock().stderr)
        self.assertEqual(support.read_gate(self.host_wt)["activeRun"]["runId"], run["runId"])
        self.ok(self.tg("abort-run"))
        self.assertIsNone(support.read_gate(self.host_wt)["activeRun"])
        self.assertIsNone(foreign.poll())
