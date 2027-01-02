"""Exercise process ownership and signal proof with synthetic process facts."""
import unittest

from platform_compat import FORCE_SIGNAL, GRACEFUL_SIGNAL
from policy import process_identity as identity


class ObservedSystem(identity.System):
    def __init__(self, own_pid, group, *, runner=None):
        self.caller = own_pid
        self.group = group
        self.runner = runner
        self.uid = 1000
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

    def is_absent(self, pid, *, is_group=False):
        return False


    def boot_time(self):
        return 1

    def killpg(self, pgid, signum):
        self.signals.append((pgid, signum))


class NativeProcessIdentity(unittest.TestCase):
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
                identity.signal_group(run, GRACEFUL_SIGNAL, system=system)
                self.assertEqual(system.signals, [], "A failed proof must send no destructive signal")
        system, run = self.scenario()
        identity.signal_group(run, GRACEFUL_SIGNAL, system=system)
        self.assertEqual(system.signals, [(200, GRACEFUL_SIGNAL)], "Positive control must reach the signal seam")
        system.starts[200] = "changed before escalation"
        identity.signal_group(run, FORCE_SIGNAL, system=system)
        self.assertEqual(system.signals, [(200, GRACEFUL_SIGNAL)])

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
                result = identity.signal_group(run, GRACEFUL_SIGNAL, system=system)
                self.assertEqual(result.status, expected)
                self.assertEqual(system.signals, [])
                if case == "later-runner":
                    self.assertTrue(result.reused)
