"""Timeouts of `t3-test-gate.py run`: limits, activity, bounded output, report, and the end and record of a run."""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from policy import invocation_error, pause_fence, process_identity, run_watch, stale_run, test_gate
from policy.process_identity import OWNED_LIVE, PROVEN_GONE, UNKNOWN, Observation, Process
from policy.run_watch import Layer, Limits
import stale_run_support as support
import test_stale_run_unit as base

CLI = ROOT / "scripts/t3-test-gate.py"
HEARTBEAT = b"[xcodebuild-guard] waiting for build slot waited=%ds\n"
STALL = b"[xcodebuild-guard] WARNING: lock holder pid=%s appears STALLED (cpu=0)\n"
SAFE = 2**53 - 1


def setUpModule():
    # The limits of the person who runs the tests must not decide them.
    for name in (run_watch.QUIET.variable, run_watch.WALL.variable):
        os.environ.pop(name, None)


def limits(quiet=0, wall=0):
    return Limits(quiet, wall, "cli", "default")


def wait_until(predicate, seconds=10.0):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def group_is_ended(pgid):
    """True once no living non-zombie process remains in `pgid` (accepts unreaped zombies in containers)."""
    processes = process_identity.SYSTEM.snapshot()
    if processes is not None:
        return not any(p.pgid == pgid and process_identity.is_living(p) for p in processes.values())
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


def process_is_ended(pid):
    """True once `pid` is absent or a zombie (accepts unreaped zombies in containers)."""
    processes = process_identity.SYSTEM.snapshot()
    if processes is not None:
        return not process_identity.is_living(processes.get(pid))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


class LimitSources(unittest.TestCase):
    LAYERS = [Layer(source, source, dict(quietTimeoutSeconds=number, wallTimeoutSeconds=number * 10))
              for number, source in enumerate(("default", "user-default", "repository", "user-project"), 1)]

    def test_each_source_wins_over_the_weaker_ones(self):
        for count, source in enumerate(("default", "user-default", "repository", "user-project"), 1):
            with self.subTest(source=source):
                self.assertEqual(run_watch.resolve_limits(self.LAYERS[:count], environ={}),
                                 Limits(count, count * 10, source, source))
        environ = {"T3_TEST_GATE_QUIET_TIMEOUT": "50", "T3_TEST_GATE_WALL_TIMEOUT": "0"}
        self.assertEqual(run_watch.resolve_limits(self.LAYERS, environ=environ), Limits(50, 0, "env", "env"))
        self.assertEqual(run_watch.resolve_limits(self.LAYERS, quiet="0060", environ=environ),
                         Limits(60, 0, "cli", "env"))

    def test_dimensions_are_independent(self):
        layers = [self.LAYERS[0], Layer("repository", "r", dict(wallTimeoutSeconds=0))]
        self.assertEqual(run_watch.resolve_limits(layers, quiet="0", environ={}), Limits(0, 0, "cli", "repository"))

    def test_invalid_text_names_its_source(self):
        for text in ("", " 5", "+5", "-1", "1.5", "5s", "86401", "9" * 5000, "٥", "1e3", "5\n"):
            for options, place in ((dict(quiet=text, environ={}), "--quiet-timeout"),
                                   (dict(wall=text, environ={}), "--wall-timeout"),
                                   (dict(quiet="5", environ={"T3_TEST_GATE_QUIET_TIMEOUT": text}),
                                    "T3_TEST_GATE_QUIET_TIMEOUT")):
                with self.subTest(text=text[:9], place=place), \
                        self.assertRaisesRegex(ValueError, f"TIMEOUT_CONFIG_INVALID: {place} .*0 to 86400") as caught:
                    run_watch.resolve_limits(self.LAYERS, **options)
                self.assertLess(len(str(caught.exception)), 300)

    def test_invalid_policy_value_counts_behind_a_flag(self):
        for value in (True, 1.0, "5", None, -1, 86401, [5]):
            layers = [self.LAYERS[0], Layer("repository", "the-file", dict(wallTimeoutSeconds=value))]
            with self.subTest(value=value), \
                    self.assertRaisesRegex(ValueError, "TIMEOUT_CONFIG_INVALID: wallTimeoutSeconds in the-file"):
                run_watch.resolve_limits(layers, wall="5", environ={})
        for value in (0, 86400):
            layers = [self.LAYERS[0], Layer("repository", "r", dict(wallTimeoutSeconds=value))]
            self.assertEqual(run_watch.resolve_limits(layers, environ={}).wall, value)


class WatchClock(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0

    def watch(self, quiet=0, wall=0):
        found = run_watch.RunWatch(limits(quiet, wall), clock=lambda: self.now, epoch=lambda: 1.8e9 + self.now)
        found.start()
        return found

    def at(self, seconds):
        self.now = 1000.0 + seconds


class Activity(WatchClock):
    def test_silent_run_stalls_and_noisy_run_reaches_the_wall(self):
        silent, noisy = self.watch(quiet=10), self.watch(quiet=10, wall=30)
        for second in range(1, 30):
            self.at(second)
            noisy.feed(b".", is_stderr=second % 2 == 0)
            self.assertIsNone(noisy.freeze())
            self.assertEqual(silent.expired(), run_watch.STALLED if second >= 10 else None)
        self.at(30)
        self.assertEqual(noisy.freeze()["status"], "timed_out")
        self.assertEqual(noisy.freeze()["quietMs"], 1000)

    def test_wall_wins_a_tie_and_the_first_reason_stays(self):
        watch = self.watch(quiet=10, wall=10)
        self.at(10)
        first = watch.freeze()
        self.assertEqual((first["status"], first["elapsedMs"], first["quietMs"]), ("timed_out", 10000, 10000))
        self.at(99)
        watch.feed(HEARTBEAT % 1, is_stderr=True)
        self.assertEqual(watch.freeze(), first)
        self.assertEqual(watch.snapshot()["activity"], "running")

    def test_late_look_finds_the_earlier_deadline(self):
        """C2: nobody looked until both limits had ended. The total time wins only a tie."""
        for quiet, wall, status in ((1, 2, "stalled"), (2, 2, "timed_out"), (3, 2, "timed_out")):
            with self.subTest(quiet=quiet, wall=wall):
                self.at(0)
                watch = self.watch(quiet, wall)
                self.at(3.5)
                self.assertEqual((watch.expired(), watch.freeze()["status"]), (status, status))

    def test_disabled_timers(self):
        watch = self.watch()
        self.at(10**6)
        self.assertIsNone(watch.remaining())
        self.assertIsNone(watch.freeze())
        self.assertEqual(self.watch(wall=5).remaining(), 5)
        self.assertEqual(self.watch(quiet=7).remaining(), 7)

    def test_snapshot_before_the_start_is_what_a_claim_stores(self):
        watch = run_watch.RunWatch(limits(600, 1800))
        self.assertEqual(watch.snapshot(), dict(
            quietTimeoutSeconds=600, wallTimeoutSeconds=1800, quietSource="cli", wallSource="default",
            activity="running", lockWaitProtectedMs=0, progressAfterLastLockWait=False))

    def test_heartbeats_each_minute_protect_a_shorter_quiet_limit(self):
        """D2: also with output of a helper between them."""
        watch = self.watch(quiet=5, wall=1000)
        for second in range(0, 601):
            self.at(second)
            if second % 60 == 0:
                watch.feed(HEARTBEAT % second, is_stderr=True)
            elif second % 60 == 20:
                watch.feed(b"helper\n", is_stderr=second % 40 == 0)
                self.assertEqual(watch.snapshot()["activity"], "lock-wait")
                self.assertTrue(watch.snapshot()["progressAfterLastLockWait"])
            self.assertIsNone(watch.freeze(), second)
        found = watch.snapshot()
        self.assertEqual((found["lockWaitedSeconds"], found["lockWaitProtectedMs"]), (600, 600000))
        self.assertFalse(found["progressAfterLastLockWait"])
        self.at(749.9)
        self.assertIsNone(watch.freeze())
        self.at(750)
        self.assertEqual(watch.snapshot()["activity"], "running")
        self.at(754.9)
        self.assertIsNone(watch.freeze())
        self.at(755)
        frozen = watch.freeze()
        self.assertEqual((frozen["status"], frozen["activityAtTrigger"], frozen["lockWaitProtectedMs"]),
                         ("stalled", "running", 750000))

    def test_quiet_time_begins_at_the_later_of_progress_and_expiry(self):
        watch = self.watch(quiet=100)
        watch.feed(HEARTBEAT % 0, is_stderr=True)
        self.at(140)
        watch.feed(b"compiled", is_stderr=False)
        self.assertEqual(watch.remaining(), 110)
        self.at(160)
        watch.feed(b"more", is_stderr=False)
        self.assertEqual(watch.remaining(), 100)

    def test_wall_ends_a_lock_wait(self):
        watch = self.watch(quiet=5, wall=100)
        watch.feed(HEARTBEAT % 0, is_stderr=True)
        self.at(100)
        frozen = watch.freeze()
        self.assertEqual((frozen["status"], frozen["activityAtTrigger"], frozen["lockWaitProtectedMs"]),
                         ("timed_out", "lock-wait", 100000))

    def test_heartbeat_in_any_division(self):
        for line in (HEARTBEAT % 7, b"[xcodebuild-guard] waiting for build slot\n",
                     b"[xcodebuild-guard] waiting for build slot: pid=5 waited=7s\r\n"):
            for size in (1, 2, 7, 40, len(line)):
                with self.subTest(line=line, size=size):
                    watch = self.watch(quiet=5)
                    for start in range(0, len(line), size):
                        watch.feed(line[start:start + size], is_stderr=True)
                    found = watch.snapshot()
                    self.assertEqual(found["activity"], "lock-wait")
                    self.assertEqual(found.get("lockWaitedSeconds"), 7 if b"waited" in line else None)
                    self.assertFalse(found["progressAfterLastLockWait"])
                    self.assertNotIn("lastProgressAt", found)
                    self.assertIn("lastOutputAt", found)

    def test_ordinary_output_is_no_guard_line(self):
        for text, is_stderr in (
            (HEARTBEAT % 7, False),
            (b"note: " + HEARTBEAT % 7, True),
            (b"[xcodebuild-guard] nested xcodebuild detected, passing through\n", True),
            (b"[xcodebuild-guard] waiting for build slots\n", True),
            (STALL % b"5", False),
            (b"[xcodebuild-guard] WARNING: lock holder pid=5 is fine\n", True),
        ):
            with self.subTest(text=text):
                watch = self.watch(quiet=5)
                self.at(4)
                watch.feed(text, is_stderr=is_stderr)
                found = watch.snapshot()
                self.assertEqual((found["activity"], watch.remaining()), ("running", 5))
                self.assertNotIn("holderStalledCount", found)
                self.assertIn("lastProgressAt", found)

    def test_unfinished_line(self):
        """Progress without a line end counts at once, and a prefix of a guard line after a short time."""
        watch = self.watch(quiet=5)
        self.at(4)
        watch.feed(b"...", is_stderr=True)
        self.assertEqual(watch.remaining(), 5)
        watch = self.watch(quiet=5)
        self.at(8.5)
        watch.feed(b"[xcode", is_stderr=True)
        self.assertEqual(watch.remaining(), 1)
        self.at(9.5)
        self.assertEqual(watch.remaining(), 4)
        watch.feed(HEARTBEAT[6:] % 3, is_stderr=True)
        self.assertEqual(watch.snapshot()["activity"], "lock-wait")
        watch = self.watch(quiet=5, wall=6)
        self.at(15)
        watch.feed(b"[xcode", is_stderr=True)
        self.at(15.5)
        self.assertEqual(watch.freeze()["status"], "timed_out")

    def test_warning_never_starts_or_renews_a_lock_wait(self):
        watch = self.watch(quiet=10)
        for second in range(1, 10):
            self.at(second)
            watch.feed(STALL % b"4321", is_stderr=True)
        found = watch.snapshot()
        self.assertEqual((found["activity"], found["holderStalledCount"], found["lastHolderStalledPid"]),
                         ("running", 9, 4321))
        self.assertNotIn("lastLockWaitAt", found)
        self.at(10)
        self.assertEqual(watch.freeze()["status"], "stalled")
        self.at(0)
        watch = self.watch(quiet=10)
        watch.feed(HEARTBEAT % 1, is_stderr=True)
        self.at(149)
        watch.feed(STALL % b"4321", is_stderr=True)
        self.assertEqual(watch.remaining(), 11)
        self.assertFalse(watch.snapshot()["progressAfterLastLockWait"])

    def test_numbers_outside_the_safe_range_are_left_out(self):
        """D5: the line itself still counts."""
        for digits, value in ((b"0", 0), (str(SAFE).encode(), SAFE), (str(SAFE + 1).encode(), None),
                              (b"1" * 17, None), (b"9" * 6000, None)):
            with self.subTest(digits=digits[:20]):
                watch = self.watch(quiet=5)
                watch.feed(b"[xcodebuild-guard] waiting for build slot waited=%ss\n" % digits, is_stderr=True)
                self.assertEqual(watch.snapshot()["activity"], "lock-wait")
                if len(digits) < 100:
                    self.assertEqual(watch.snapshot().get("lockWaitedSeconds"), value)
                watch.feed(STALL % digits, is_stderr=True)
                if len(digits) < 100:
                    self.assertEqual(watch.snapshot()["holderStalledCount"], 1)
                    self.assertEqual(watch.snapshot().get("lastHolderStalledPid"), value or None)
        self.assertEqual(run_watch._milliseconds(1e30), SAFE)
        self.assertEqual(run_watch._milliseconds(-1), 0)

    def test_first_observations_are_urgent(self):
        watch = self.watch()
        counts = []
        for line in (HEARTBEAT % 1, HEARTBEAT % 2, STALL % b"5", STALL % b"5", b"text\n"):
            watch.feed(line, is_stderr=True)
            counts.append(watch.urgent)
        self.assertEqual(counts, [1, 1, 2, 2, 2])


class Report(WatchClock):
    def frozen(self, *events, wall=100, quiet=0):
        self.at(0)
        watch = self.watch(quiet, wall)
        for second, text in events:
            self.at(second)
            watch.feed(text, is_stderr=True)
        self.at(wall or quiet)
        return watch.freeze(), watch.snapshot()

    def test_guidance_is_the_same_for_a_queue_and_a_silent_acquisition(self):
        """D9: nothing that was observed differs, so the text stays conditional."""
        text = run_watch.guidance(*self.frozen((50, HEARTBEAT % 50)))
        self.assertIn("If the run was still waiting for a build slot", text)
        self.assertIn("If it acquired the slot silently", text)
        self.assertIn("--category flaky-or-env", text)
        self.assertIn("no proof", text)

    def test_other_guidance_suggests_no_category(self):
        for events, context in ((((50, HEARTBEAT % 50), (60, b"Compiling\n")), "context only"),
                                (((10, b"Compiling\n"),), None)):
            text = run_watch.guidance(*self.frozen(*events))
            self.assertNotIn("--category", text)
            self.assertIn("[T3_TEST_GATE_TIMEOUT]", text)
            self.assertEqual("context only" in text, bool(context))
        text = run_watch.guidance(*self.frozen((1, HEARTBEAT % 1), wall=500))
        self.assertNotIn("--category", text)
        self.assertIn("As context only", text)
        self.assertIn("about 150 s", text)

    def line(self, **changes):
        termination, watch = self.frozen((50, HEARTBEAT % 50), (51, STALL % b"77"))
        options = dict(outcome="killed", signals=["SIGTERM", "SIGKILL"], processes=[], tails=("", ""),
                       confirmation="confirmed")
        line = run_watch.report_line(termination, watch, **{**options, **changes})
        self.assertEqual(line.count("\n"), 1)
        prefix, body = line.split(" ", 1)
        self.assertEqual(prefix, "[T3_TEST_GATE_TIMEOUT]")
        return json.loads(body)

    def test_fields(self):
        body = self.line()
        self.assertLessEqual({
            "status", "activityAtTrigger", "progressAfterLastLockWait", "elapsedMs", "quietMs", "lockWaitProtectedMs",
            "quietTimeoutSeconds", "wallTimeoutSeconds", "quietSource", "wallSource", "signals", "groupOutcome",
            "stateConfirmation", "processes", "stdoutTail", "stderrTail", "lastLockWaitAt", "lockWaitedSeconds"},
            set(body))
        self.assertEqual((body["lastHolderStalledPid"], body["holderStalledCount"]), (77, 1))
        self.assertFalse({"persistenceError", "droppedBytes", "recovery", "processesUnavailable"} & set(body))
        body = self.line(error="lock\x1b is busy" + "x" * 900, dropped=dict(stderr=5), recovery="abort-run",
                         processes=None)
        self.assertEqual((body["droppedBytes"], body["recovery"], body["processesUnavailable"]),
                         (dict(stderr=5), "abort-run", True))
        self.assertLessEqual(len(body["persistenceError"]), 400)

    def test_process_rows_are_bounded_and_have_no_arguments(self):
        row = dict(pid=1, ppid=1, pgid=1, elapsed="1", cpu="0", state="S", comm="x\x1b[0m")
        body = self.line(processes=[row] * 99)
        self.assertEqual(len(body["processes"]), 64)
        self.assertEqual(body["processes"][0]["comm"], "x\\u001b[0m")
        listed = ("  20  10  20 00:05 0:01.00 S /usr/bin/my tool\n 21 20 20 00:05 0:00.00 Z (sh)\n"
                  " 22 1 30 00:05 0:00.00 S sh\nbroken\n 23 20 20 00:05 0:00.00 R sh\n")
        self.assertEqual([(row["pid"], row["comm"]) for row in process_identity.parse_rows(listed, 20)],
                         [(20, "my tool"), (23, "sh")])

    def test_tail_is_redacted_cut_and_printable(self):
        secret = b"password=hunter2hunter2\n"
        self.assertNotIn("hunter2", run_watch.safe_tail(secret, len(secret)))
        cut = run_watch.safe_tail(b"ter2hunter2\nok\n", 9999)
        self.assertEqual(cut, "ok\n")
        self.assertNotIn("zzz", run_watch.safe_tail(b"zzz", 9999))
        text = "\x1b[31mred\x1b[0m\r\na\x07\u202e".encode()
        self.assertEqual(run_watch.safe_tail(text, len(text)), "red\na\\u0007\\u202e")
        self.assertLessEqual(len(run_watch.safe_tail("ä\n".encode() * 4000, 12000).encode()), 2048)

    def test_secret_in_front_of_growing_bytes(self):
        """C3: each invalid byte becomes three, so the text is longer than the captured tail."""
        secret = "".join(f"{number:04x}" for number in range(0xa000, 0xa00c))
        for rest in (670, 676, 680):
            for captured in (700, 1200):
                tail = b"\xff" * captured + f"\nTOKEN={secret} ".encode() + b"\xff" * rest
                self.assertLessEqual(len(tail), invocation_error.MAX_CAPTURE_CHUNK)
                found = run_watch.safe_tail(tail, len(tail))
                with self.subTest(rest=rest, captured=captured):
                    self.assertFalse([part for part in (secret[at:at + 4] for at in range(len(secret) - 3))
                                      if part in found])

    def test_tail_keeps_only_the_numbers_of_a_guard_line(self):
        text = (b"[xcodebuild-guard] waiting for build slot holder=/Users/someone/App waited=61s\n"
                b"[xcodebuild-guard] WARNING: lock holder pid=5 appears STALLED cmd=/Users/someone/App\n")
        tail = run_watch.safe_tail(text, len(text))
        self.assertNotIn("someone", tail)
        self.assertIn("waited=61s", tail)


class Writers(unittest.TestCase):
    def pipe(self):
        """(reading end, writing stream) without a Python buffer on the reading side."""
        source, target = os.pipe()
        stream = os.fdopen(target, "w")
        self.addCleanup(stream.close)
        self.addCleanup(os.close, source)
        return source, stream

    @staticmethod
    def read_all(source, found, size, pause=0.0):
        while len(found) < size:
            found += os.read(source, 65536)
            time.sleep(pause)

    def test_burst_is_lossless(self):
        """D3: 8 MiB through a pipe and into a file."""
        data = os.urandom(8 << 20)
        source, stream = self.pipe()
        found = bytearray()
        reader = threading.Thread(target=self.read_all, args=(source, found, len(data)), daemon=True)
        reader.start()
        with tempfile.TemporaryFile("w+b") as file:
            writers = run_watch.BoundedFdWriter(stream), run_watch.BoundedFdWriter(file)
            for writer in writers:
                for start in range(0, len(data), 4096):
                    writer.write(data[start:start + 4096])
            run_watch.drain(writers, cap=20, stall=5)
            reader.join(20)
            file.seek(0)
            self.assertEqual(file.read(), data)
        self.assertEqual(bytes(found), data)
        self.assertEqual([writer.dropped for writer in writers], [0, 0])

    def test_stalled_reader_drops_the_oldest_and_counts_all(self):
        source, stream = self.pipe()
        writer = run_watch.BoundedFdWriter(stream)
        writer.limit_wait(1)
        self.assertEqual(writer.enqueue_wait, 0.25)
        writer.limit_wait(0.4)
        self.assertEqual(writer.enqueue_wait, 0.1)
        total, began = 3 << 20, time.monotonic()
        for number in range(total // 4096):
            writer.write(b"%04096d" % number)
        # Only the first full queue waits. A reader that takes nothing gets no second chance.
        self.assertLess(time.monotonic() - began, 2)
        self.assertGreater(writer.dropped, 1 << 20)
        writer.write("the notice\n", is_notice=True)
        began = time.monotonic()
        run_watch.drain([writer], cap=5, stall=0.2)
        self.assertLess(time.monotonic() - began, 1)
        os.set_blocking(source, False)
        taken = len(os.read(source, 1 << 20))
        self.assertTrue(wait_until(lambda: not writer.pending(with_notices=True)))
        rest = b""
        with contextlib.suppress(BlockingIOError):
            while True:
                rest += os.read(source, 1 << 20)
        self.assertTrue(rest.endswith(b"the notice\n"))
        # The chunk in flight was counted as lost and can still arrive, so nothing is missing from the sum.
        self.assertGreaterEqual(writer.dropped + taken, total - 4096)
        self.assertLessEqual(writer.dropped, total)

    def test_short_writes_keep_the_limit(self):
        """C5: a write that joins the last chunk needs room as well."""
        _, stream = self.pipe()
        writer = run_watch.BoundedFdWriter(stream)
        writer.enqueue_wait = 0
        writer.write(b"x" * (1 << 18))  # More than the pipe takes, so the thread stands still from here on.
        self.assertTrue(wait_until(lambda: not writer._queue))
        writer.write(b"x" * (writer.BYTES - 100))
        for _ in range(200):
            writer.write(b"y" * 60)
            self.assertLessEqual(writer._size, writer.BYTES)
        self.assertGreater(writer.dropped, 0)

    def test_shutdown_counts_what_is_left_behind_its_limit(self):
        now = [0.0]
        source, stream = self.pipe()
        writer = run_watch.BoundedFdWriter(stream, clock=lambda: now[0])
        writer.write(b"x" * 500000)
        self.assertTrue(wait_until(lambda: 0 < writer.pending(with_notices=True)))
        time.sleep(0.1)

        def sleep(seconds):
            now[0] += 0.3
            writer._progress_at = now[0]  # It writes something all the time, but not enough.
        run_watch.drain([writer], cap=5, stall=0.5, clock=lambda: now[0], sleep=sleep)
        self.assertGreaterEqual(now[0], 5)
        self.assertLess(now[0], 6)
        self.assertEqual(writer.pending(with_notices=True), 0)
        self.assertGreaterEqual(writer.dropped, 500000 - (1 << 16))

    def test_closed_reader_is_no_loss(self):
        source, target = os.pipe()
        os.close(source)
        with os.fdopen(target, "w") as stream:
            writer = run_watch.BoundedFdWriter(stream)
            writer.write("text")
            self.assertTrue(wait_until(lambda: writer.is_closed_outside))
            writer.write("more")
            run_watch.drain([writer], cap=1, stall=1, with_notices=True)
            self.assertEqual(writer.dropped, 0)

    def test_stream_without_a_descriptor(self):
        text = io.StringIO()
        writer = run_watch.BoundedFdWriter(text)
        self.assertEqual(writer.write(b"bytes "), 6)
        writer.write("text", is_notice=True)
        self.assertEqual(text.getvalue(), "bytes text")
        self.assertEqual(writer.pending(with_notices=True), 0)


class Supervision(WatchClock):
    """C2: a command on a clock that only waiting moves."""

    def supervise(self, watch, ends_at, late_output=None):
        def has_ended(seconds=0.0):
            self.now = max(self.now, min(self.now + seconds, 1000 + ends_at))
            return self.now >= 1000 + ends_at

        def sleep(seconds):
            self.now += seconds
            if late_output:
                watch.feed(late_output, is_stderr=False)

        with mock.patch.object(invocation_error.time, "sleep", sleep):
            return invocation_error._is_expired(SimpleNamespace(has_ended=has_ended), watch)

    def test_late_end_does_not_beat_a_deadline(self):
        for quiet, wall, ends_at, status in ((0, 1, 1.02, "timed_out"), (1, 0, 1.02, "stalled"),
                                             (1, 1, 1.02, "timed_out"), (1, 1.01, 1.02, "stalled"),
                                             (1, 2, 0.99, None)):
            with self.subTest(quiet=quiet, wall=wall, ends_at=ends_at):
                self.at(0)
                watch = self.watch(quiet, wall)
                self.assertEqual(self.supervise(watch, ends_at), bool(status))
                self.assertEqual((watch.freeze() or {}).get("status"), status)

    def test_output_in_the_pipe_moves_only_the_quiet_deadline(self):
        for wall, is_expired in ((9, False), (1.03, True)):
            with self.subTest(wall=wall):
                self.at(0)
                watch = self.watch(1, wall)
                self.assertEqual(self.supervise(watch, 1.5, b"waiting in the pipe"), is_expired)
                self.assertEqual((watch.freeze() or {}).get("status"), "timed_out" if is_expired else None)


class Launching(unittest.TestCase):
    def test_wait_leaves_the_process_unreaped(self):
        for has_queue in (True, False):
            if has_queue and not hasattr(invocation_error.select, "kqueue"):
                continue
            fake = SimpleNamespace(**{name: value for name, value in vars(invocation_error.select).items()
                                      if has_queue or name != "kqueue"})
            with self.subTest(has_queue=has_queue), mock.patch.object(invocation_error, "select", fake):
                child = subprocess.Popen(["/bin/sh", "-c", "read x; exit 7"], stdin=subprocess.PIPE)
                self.assertFalse(invocation_error._has_ended(child.pid, 0.05))
                child.stdin.close()
                self.assertTrue(invocation_error._has_ended(child.pid, 10))
                self.assertTrue(invocation_error._has_ended(child.pid, 0))
                self.assertEqual(child.wait(), 7)

    def test_deadline_ends_a_launcher_that_never_answers(self):
        """The command never starts, and both pipes of the launcher stay open."""
        ended = []

        def end(launch):
            ended.append(launch.proc.pid)
            os.killpg(launch.proc.pid, signal.SIGKILL)
            launch.wait()
            return "ended"

        for orders in (b"", b"x" * (1 << 20)):  # Nothing to read at first, or more than the pipe takes.
            with self.subTest(size=len(orders)), \
                    mock.patch.object(invocation_error, "_LAUNCHER", "import time; time.sleep(60)"), \
                    mock.patch.object(invocation_error, "_orders", return_value=orders):
                result = invocation_error.run_managed_with_tee(
                    ["true"], cwd="/", env={}, watch=run_watch.RunWatch(limits(wall=1)), on_timeout=end,
                    streams=(io.BytesIO(), io.BytesIO()))
            self.assertEqual((result["exitCode"], result["timeout"], result["preExecUsageRejected"],
                              result["spawnFailureKind"]), (124, "ended", False, None))
        self.assertEqual(len(ended), 2)

    def test_only_a_run_without_evidence_stops_reading_for_a_lost_reader(self):
        """C8"""
        class Lost(io.BytesIO):
            is_closed_outside = True

        command = [sys.executable, "-c", "import os\nfor _ in range(99): os.write(1, b'x' * 65536)"]
        for stops_unread in (True, False):
            result = invocation_error.run_managed_with_tee(command, cwd="/", env=dict(os.environ),
                                                           streams=(Lost(), io.BytesIO()), stops_unread=stops_unread)
            self.assertEqual(result["exitCode"] == 0, not stops_unread)

    def test_hangup_is_forwarded_unless_it_is_ignored(self):
        previous = signal.getsignal(signal.SIGHUP)
        self.addCleanup(signal.signal, signal.SIGHUP, previous)
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        self.assertIn(signal.SIGHUP, invocation_error._forwarded_signals())
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.assertEqual(invocation_error._forwarded_signals(), (signal.SIGTERM, signal.SIGINT))


class Publication(WatchClock):
    def setUp(self):
        super().setUp()
        self.stored, self.answers, self.warnings = [], [], []
        self.subject = self.watch(quiet=500)
        self.publisher = test_gate.WatchPublisher(self.subject, self.publish, self.warnings.append)

    def publish(self, snapshot):
        self.stored.append((self.now - 1000, snapshot["activity"]))
        return self.answers.pop(0) if self.answers else True

    def run_until(self, seconds):
        while self.now < 1000 + seconds:
            self.now += 0.25
            self.assertTrue(self.publisher.step())

    def test_writes_are_rare_and_the_first_heartbeat_is_early(self):
        self.run_until(2)
        self.subject.feed(HEARTBEAT % 1, is_stderr=True)
        self.run_until(10)
        self.assertEqual(self.stored, [(2.25, "lock-wait")])
        for _ in range(200):
            self.subject.feed(b"text\n", is_stderr=True)
            self.run_until(self.now - 1000 + 0.25)
        self.assertEqual([moment for moment, _ in self.stored], [2.25, 17.25, 32.25, 47.25])

    def test_unchanged_activity_is_not_stored_again(self):
        self.run_until(100)
        self.assertEqual(len(self.stored), 1)

    def test_lasting_failure_is_reported_once(self):
        self.answers = [False] * 9
        self.run_until(100)
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("[T3_TEST_GATE_WATCH]", self.warnings[0])

    def test_end_of_the_publication(self):
        self.answers = [None]
        self.now += 20
        self.assertFalse(self.publisher.step())
        self.now += 500
        self.subject.freeze()
        self.assertFalse(self.publisher.step())
        self.assertEqual(len(self.stored), 1)


TERMINATION = dict(status="stalled", triggeredAt="t", elapsedMs=9, quietMs=8, lockWaitProtectedMs=0,
                   activityAtTrigger="running", progressAfterLastLockWait=False, phase="terminating",
                   evidenceKind="verification", planningBaseline=False, members=[dict(pid=20, start="leader")])
WATCH = dict(quietTimeoutSeconds=5, wallTimeoutSeconds=50, quietSource="cli", wallSource="default",
             activity="running", lockWaitProtectedMs=0, progressAfterLastLockWait=False, holderStalledCount=2,
             lastHolderStalledPid=77)
ENDED = Observation(UNKNOWN, False, (), "no leader", group_ended=True)
LOST = Observation(UNKNOWN, False, (), "no proof")


def marked(**changes):
    return dict(WATCH, termination=dict(TERMINATION, **changes))


def active(**extra):
    return base.run_record(**{**dict(tier="task-full", suiteKey="key", issuedRevision=5), **extra})


class StoredGate(base.GateFixture):
    def setUp(self):
        super().setUp()
        self.reset(watch=dict(WATCH))

    def reset(self, **run):
        self.saves.clear()
        self.stored = dict(revision=5, lease=dict(headSha=base.HEAD, issuedRevision=5), scope="final-gate",
                           activeRun=active(**run))

    def assert_recorded(self, outcome, status="stalled"):
        self.assertIsNone(self.stored["activeRun"])
        self.assertIsNone(self.stored["lease"])
        row, = self.stored["timedOutRuns"]
        self.assertEqual((row["runId"], row["groupOutcome"], row["timeoutStatus"]), ("run", outcome, status))
        pending = self.stored["pendingFailureDiagnosis"]
        self.assertEqual((pending["exitCode"], pending["preExecUsageRejected"], pending["spawnFailureKind"],
                          pending["timeoutStatus"], pending["timeout"]["groupOutcome"]),
                         (124, False, None, status, outcome))
        self.assertNotIn("cancelledRuns", self.stored)


class Records(StoredGate):
    def test_only_a_known_output_has_a_digest(self):
        """D11"""
        for digest in (None, "d" * 64):
            self.reset(watch=marked())
            test_gate.record_timeout(self.stored, self.stored["activeRun"], "killed", digest)
            self.assert_recorded("killed")
            self.assertEqual(self.stored["pendingFailureDiagnosis"].get("outputEvidenceDigest"), digest)
            self.assertEqual(self.stored["pendingFailureDiagnosis"]["timeout"]["lastHolderStalledPid"], 77)

    def test_planning_needs_no_diagnosis(self):
        self.reset(watch=marked(planningBaseline=True))
        test_gate.record_timeout(self.stored, self.stored["activeRun"], "terminated")
        self.assertNotIn("pendingFailureDiagnosis", self.stored)
        self.assertTrue(self.stored["timedOutRuns"][0]["planningBaseline"])

    def test_history_is_bounded_and_unique(self):
        self.reset(watch=marked())
        self.stored["timedOutRuns"] = [dict(runId=f"r{number}") for number in range(20)] + [dict(runId="run")]
        test_gate.record_timeout(self.stored, self.stored["activeRun"], "ended")
        names = [row["runId"] for row in self.stored["timedOutRuns"]]
        self.assertEqual(names, [*(f"r{number}" for number in range(1, 20)), "run"])

    def test_foreign_lease_stays(self):
        self.reset(watch=marked())
        self.stored["lease"]["issuedRevision"] = 9
        test_gate.record_timeout(self.stored, self.stored["activeRun"], "ended")
        self.assertEqual(self.stored["lease"]["issuedRevision"], 9)


class Recovery(StoredGate):
    """What every other process does with a run whose timeout has been stored but not settled."""

    def recover(self, seen, allow_signal, phase="terminating", **cancel):
        self.reset(watch=marked(phase=phase), **cancel)
        sent = []

        def signal_group(run, signum, **options):
            sent.append((signum.name, options["members"]))
            return seen[min(len(sent), len(seen)) - 1]  # What the proof in front of the signal has found.

        observe = lambda run, **_: seen[min(len(sent), len(seen) - 1)]
        with mock.patch.object(process_identity, "observe", side_effect=observe), \
                mock.patch.object(process_identity, "signal_group", signal_group):
            result = stale_run.cancel_run(self.repo, "run", stale_run.NEWER_STATE, system=self.clock,
                                          allow_signal=allow_signal)
        return result["status"], sent

    def test_ended_group_is_settled_without_a_signal(self):
        for seen in (base.GONE, ENDED):
            for allow_signal in (True, False):
                for phase in ("terminating", "incomplete"):
                    with self.subTest(seen=seen.status, allow_signal=allow_signal, phase=phase):
                        began = self.clock.now
                        self.assertEqual(self.recover([seen], allow_signal, phase), (stale_run.SETTLED, []))
                        self.assert_recorded("terminated")
                        self.assertNotIn("outputEvidenceDigest", self.stored["pendingFailureDiagnosis"])
                        # Only a runner that may still live gets a moment to settle by itself.
                        waits = seen is ENDED and phase == "terminating"
                        self.assertAlmostEqual(self.clock.now - began, 2.0 if waits else 0.0, delta=0.1)

    def test_living_group(self):
        status, sent = self.recover([base.LIVE], False)
        self.assertEqual((status, sent, self.saves), (stale_run.ALIVE, [], []))
        members = ((20, "leader"),)
        status, sent = self.recover([base.LIVE, ENDED], True)
        self.assertEqual((status, sent), (stale_run.SETTLED, [("SIGTERM", members)]))
        self.assert_recorded("terminated")
        status, sent = self.recover([base.LIVE, base.LIVE, ENDED], True)
        self.assertEqual((status, [name for name, _ in sent]), (stale_run.SETTLED, ["SIGTERM", "SIGKILL"]))
        self.assert_recorded("killed")
        status, sent = self.recover([base.LIVE], True)
        self.assertEqual((status, len(sent)), (stale_run.INCOMPLETE, 2))
        self.assertEqual(self.stored["activeRun"]["watch"]["termination"]["phase"], "incomplete")
        self.assertNotIn("cancel", self.stored["activeRun"])

    def test_group_without_a_proof_is_kept(self):
        for allow_signal in (True, False):
            self.assertEqual(self.recover([LOST], allow_signal), (stale_run.RETAINED, []))
            self.assertEqual(self.saves, [])

    def test_intent_and_marker_exclude_each_other(self):
        self.reset(watch=marked())
        gate = stale_run.Gate(self.repo, 6, self.clock)
        self.assertIsNone(stale_run._write_intent(gate, "run", stale_run.NEWER_STATE, (), None))
        self.assertIsNone(stale_run._clear(gate, "run", "try"))
        self.assertIsNone(stale_run._active(self.stored, "run").get("cancel"))
        self.assertEqual((self.saves, self.stored["revision"]), ([], 5))

    def test_marker_that_arrives_before_the_intent(self):
        """The observation found an unmarked run, and its timeout won before the intent was stored."""
        def arrive(name):
            if name == "observed":
                self.stored["activeRun"]["watch"] = marked()
                self.seen = ENDED

        self.seen = base.LIVE
        with mock.patch.object(process_identity, "observe", side_effect=lambda run, **_: self.seen):
            result = stale_run.cancel_run(self.repo, "run", stale_run.NEWER_STATE, system=self.clock, checkpoint=arrive)
        self.assertEqual(result["status"], stale_run.SETTLED)
        self.assert_recorded("terminated")

    def test_pause_settles_a_marked_run(self):
        for seen, is_settled in ((base.GONE, True), (ENDED, True), (LOST, False)):
            with self.subTest(seen=seen), mock.patch.object(process_identity, "observe", return_value=seen):
                self.reset(watch=marked(phase="incomplete"))
                self.stored["pause"] = dict(base.PAUSE)
                with mock.patch.object(pause_fence, "_is_held_by_another", return_value=False):
                    status = pause_fence.finish_pause(self.repo, system=self.clock)["status"]
                self.assertEqual(status, "finished" if is_settled else "incomplete")
                self.assertEqual("pause" in self.stored, not is_settled)
                if is_settled:
                    self.assert_recorded("terminated")

    def abort(self, seen, kill, arrive=None):
        gate = stale_run.Gate(self.repo, 6, self.clock, arrive)
        with mock.patch.object(process_identity, "observe", side_effect=lambda run, **_: seen), \
                mock.patch.object(process_identity, "signal_group") as sent:
            try:
                return test_gate._abort(gate, None, kill)
            finally:
                self.assertFalse(sent.called)

    def test_abort_settles_without_a_signal(self):
        for kill in (False, True):
            self.reset(watch=marked(phase="incomplete"))
            self.abort(ENDED, kill)
            self.assert_recorded("terminated")
        self.reset(watch=marked())
        with self.assertRaisesRegex(ValueError, "ACTIVE_RUN_PROCESS_ALIVE"):
            self.abort(base.LIVE, False)
        self.assertEqual((self.saves, self.stored["revision"]), ([], 5))

    def test_marker_during_an_abort_costs_no_revision(self):
        """The marker appears between the look of the abort and its write."""
        reads = []
        original = stale_run.Gate.read

        def read(gate):
            reads.append(1)
            if len(reads) == 2:
                self.stored["activeRun"]["watch"] = marked(phase="incomplete")
            return original(gate)

        with mock.patch.object(stale_run.Gate, "read", read):
            self.abort(base.GONE, False)
        self.assert_recorded("terminated")
        row, = self.stored["timedOutRuns"]
        self.assertEqual(self.stored["pendingFailureDiagnosis"]["gateRevision"], 6)


class FakeLaunch:
    def __init__(self, ends=True):
        self.proc, self.ends, self.waits, self.forwarded = SimpleNamespace(pid=20), ends, 0, []

    def has_ended(self, seconds=0.0):
        return self.ends

    def wait(self):
        self.waits += 1

    def forward(self, signum, frame=None):
        self.forwarded.append(signum)


class EndOfRun(StoredGate):
    def setUp(self):
        super().setUp()
        self.clock.identities = {1000: "own", 20: "leader"}
        self.clock.group_rows = lambda pgid, timeout: [dict(pid=pgid)]
        self.seen, self.order = [base.LIVE, ENDED], []
        self.subject = run_watch.RunWatch(limits(quiet=5), clock=lambda: self.clock.now)
        self.subject.start()
        self.clock.now += 5
        self.assertEqual(self.subject.freeze()["status"], "stalled")
        self.reset(watch=dict(WATCH))

    def signal_group(self, run, signum, **options):
        found = self.seen[min(len(self.order), len(self.seen) - 1)]
        if found.status == OWNED_LIVE:
            self.order.append(signum.name)
        return found

    def end(self, launch=None, run_id="run", checkpoint=None):
        launch = launch or FakeLaunch()
        with mock.patch.object(process_identity, "observe",
                               side_effect=lambda run, **_: self.seen[min(len(self.order), len(self.seen) - 1)]), \
                mock.patch.object(process_identity, "signal_group", self.signal_group):
            return test_gate.end_timed_out_run(launch, self.subject, cwd=self.repo, run_id=run_id, system=self.clock,
                                               checkpoint=checkpoint or self.order_marker)

    def order_marker(self, name):
        if name == "timeout-marked" and self.seen[0] is base.LIVE:
            self.assertEqual(self.order, [])
            self.assertEqual(self.stored["activeRun"]["watch"]["termination"]["members"],
                             [dict(pid=20, start="leader")])

    def settle(self, end, digest="d" * 64):
        return test_gate.settle_timed_out_run(self.repo, "run", end, digest, system=self.clock)

    def lock(self):
        return mock.patch.object(test_gate, "_save_test_gate_cas", side_effect=ValueError(test_gate.LOCK_IS_BUSY))

    def test_marker_signal_and_record(self):
        for seen, sent, outcome in (([base.LIVE, ENDED], ["SIGTERM"], "terminated"),
                                    ([base.LIVE, base.LIVE, ENDED], ["SIGTERM", "SIGKILL"], "killed"),
                                    ([ENDED], [], "ended")):
            with self.subTest(outcome=outcome):
                self.seen, launch = seen, FakeLaunch()
                self.order.clear()
                self.reset(watch=dict(WATCH))
                end = self.end(launch)
                self.assertEqual((end.signals, end.outcome, end.group_ended, end.has_marker, launch.waits),
                                 (sent, outcome, True, True, 1))
                self.assertEqual(self.settle(end), dict(stateConfirmation="confirmed"))
                self.assert_recorded(outcome)
                self.assertEqual(self.stored["pendingFailureDiagnosis"]["outputEvidenceDigest"], "d" * 64)

    def test_surviving_group_keeps_the_claim(self):
        self.seen, launch = [base.LIVE], FakeLaunch(ends=False)
        end = self.end(launch)
        self.assertEqual((end.group_ended, end.outcome, end.signals, launch.waits),
                         (False, "incomplete", ["SIGTERM", "SIGKILL"], 0))
        self.assertEqual(self.settle(end), dict(stateConfirmation="confirmed"))
        self.assertEqual(self.stored["activeRun"]["watch"]["termination"]["phase"], "incomplete")
        self.assertIsNone(self.stored["lease"])
        self.assertNotIn("timedOutRuns", self.stored)

    def test_managed_group_without_a_proof_gets_no_signal(self):
        self.seen, launch = [LOST], FakeLaunch(ends=False)
        end = self.end(launch)
        self.assertEqual((end.group_ended, end.signals, launch.forwarded), (False, [], []))

    def test_unmanaged_child_is_signalled_by_its_parent(self):
        from platform_compat import FORCE_SIGNAL, GRACEFUL_SIGNAL
        self.seen, launch = [LOST], FakeLaunch(ends=False)
        end = self.end(launch, run_id=None)
        self.assertEqual(launch.forwarded, [GRACEFUL_SIGNAL, FORCE_SIGNAL])
        self.assertEqual((end.signals, end.has_marker, self.saves), (["SIGTERM", "SIGKILL"], False, []))

    def test_busy_state_delays_the_signal_only_for_a_moment(self):
        """D1: without a marker, then with one and a busy state at the end."""
        began = self.clock.now
        with self.lock():
            end = self.end()
            self.assertEqual((end.has_marker, end.signals), (False, ["SIGTERM"]))
            self.assertLess(self.clock.now - began, 4)
            settled = self.settle(end)
        self.assertEqual(settled["stateConfirmation"], "unconfirmed")
        self.assertIn("busy", settled["persistenceError"])
        self.assertNotIn("termination", self.stored["activeRun"]["watch"])
        self.assertEqual(self.settle(end), dict(stateConfirmation="confirmed"))
        self.assert_recorded("terminated")
        self.order.clear()
        self.reset(watch=dict(WATCH))
        end = self.end()
        with self.lock():
            settled = self.settle(end)
        self.assertEqual((end.has_marker, settled["stateConfirmation"]), (True, "unconfirmed"))
        self.assertTrue(stale_run.has_termination_marker(self.stored["activeRun"]))

    def test_unconfirmed_end_claims_no_lease_and_no_diagnosis(self):
        """C9"""
        cli, claim = support.load_script("t3-test-gate.py"), "diagnosis is REQUIRED"

        def footer(end, settled):
            notes = []
            output = SimpleNamespace(settle=dict, told_loss=lambda: None, notice=notes.append)
            code = cli._end_of_timed_out_run(output, end, settled, [(b"", 0)] * 2, metrics=None, tier="task-full",
                                             run_id="run", head=base.HEAD, cwd=self.repo, pgid=20)
            self.assertEqual(code, 124)
            return "".join(notes)

        end = self.end()._replace(processes=[])
        with self.lock():
            text = footer(end, self.settle(end))
        self.assertIsNotNone(self.stored["lease"])
        for word in (claim, "is revoked", "record-failure-cause"):
            self.assertNotIn(word, text)
        self.assertLess(text.index("Recovery: python3"), text.index("Run the recovery command above first"))
        self.assertIn("status --cwd", text)
        text = footer(end, dict(stateConfirmation="unconfirmed"))  # The claim has disappeared. Nothing to recover.
        self.assertNotIn(claim, text)
        self.assertNotIn("recovery command", text)
        text = footer(end, self.settle(end))
        self.assertIn(claim, text)
        self.assertIn("record-failure-cause", text)

    @staticmethod
    def kill_group(pgid):
        with contextlib.suppress(OSError):
            os.killpg(pgid, signal.SIGKILL)

    def test_ended_leader_with_a_living_helper(self):
        """C1: the leader ended before the end of the run looked at it, and no helper was verified before."""
        for run_id in ("run", None):
            with self.subTest(run_id=run_id):
                child = subprocess.Popen(["/bin/sh", "-c", "sleep 60 & exit 0"], start_new_session=True)
                self.addCleanup(self.kill_group, child.pid)
                self.assertTrue(invocation_error._has_ended(child.pid, 10))
                self.reset(watch=dict(WATCH), pid=os.getpid(), pgid=child.pid)
                launch = SimpleNamespace(proc=child, has_ended=lambda seconds=0.0: True, wait=child.wait,
                                         forward=lambda signum: self.fail("the proof needs no fallback"))
                end = test_gate.end_timed_out_run(launch, self.subject, cwd=self.repo, run_id=run_id,
                                                  system=process_identity.SYSTEM)
                self.assertEqual((end.signals, end.outcome, end.group_ended), (["SIGTERM"], "terminated", True))
                self.assertEqual(len(end.termination["members"]), 1)
                self.assertTrue(wait_until(lambda: group_is_ended(child.pid), seconds=4.0))

    def test_earlier_cancellation_wins(self):
        intent = dict(operationId="o", reason=stale_run.NEWER_STATE, requestedAt="t", leaseRevision=5, members=[])
        self.reset(watch=dict(WATCH), cancel=intent)
        end = self.end()
        self.assertTrue(end.is_cancelled)
        self.assertEqual((self.settle(end), self.order), (dict(cancelled=True), []))
        self.assertNotIn("termination", self.stored["activeRun"]["watch"])

    def test_claim_that_has_disappeared(self):
        """D4: a stored marker proves that the timeout came first. Without one, the run was cleared by somebody."""
        successor = active(runId="next")
        end = self.end()
        for history, confirmation in (({}, "unconfirmed"),
                                      (dict(timedOutRuns=[dict(runId="run", timeoutStatus="stalled")]), "confirmed"),
                                      (dict(failureHistory=[dict(runId="run", timeoutStatus="stalled")]), "confirmed")):
            self.stored = dict(revision=9, lease=None, activeRun=successor, **history)
            before = json.dumps(self.stored)
            self.assertEqual(self.settle(end), dict(stateConfirmation=confirmation))
            self.assertEqual(json.dumps(self.stored), before)
        end = end._replace(has_marker=False)
        self.stored = dict(revision=9, lease=None, activeRun=successor, failureHistory=[dict(runId="run")])
        with self.assertRaises(test_gate.RunGoneError):
            self.settle(end)
        self.stored["cancelledRuns"] = [dict(runId="run")]
        self.assertEqual(self.settle(end), dict(cancelled=True))
        self.assertEqual(self.stored["revision"], 9)

    def test_publication_stops_at_an_intent_or_a_marker(self):
        publisher = test_gate.watch_publisher(self.repo, "run", 20, self.subject, self.fail, system=self.clock)
        own = dict(pid=os.getpid())
        for run, answer in ((own, True), (dict(own, pgid=21), None), (dict(own, runId="next"), None), ({}, None),
                            (dict(own, cancel=dict(reason="x")), None), (dict(own, watch=marked()), None)):
            with self.subTest(run=run):
                self.reset(**run)
                self.assertEqual(publisher._publish(dict(WATCH)), answer)
                self.assertEqual(len(self.saves), 1 if answer else 0)
        self.reset(**own)
        with self.lock():
            self.assertFalse(publisher._publish(dict(WATCH)))


class CommandLine(unittest.TestCase):
    """`run` without a workflow, with real processes."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.env = {**os.environ, "HOME": str(self.folder), "PYTHONDONTWRITEBYTECODE": "1"}
        self.env.pop("T3_TEST_POLICY_CONFIG", None)

    def arguments(self, *args):
        return [sys.executable, "-B", str(CLI), "run", "--cwd", str(self.folder), *args]

    def run_cli(self, *args, **options):
        return subprocess.run(self.arguments(*args), env=self.env, cwd=self.folder, capture_output=True, text=True,
                              timeout=40, **options)

    def report(self, result):
        self.assertEqual(result.returncode, 124, result.stderr)
        line, = [line for line in result.stderr.splitlines() if line.startswith("[T3_TEST_GATE_TIMEOUT] ")]
        return json.loads(line.split(" ", 1)[1])

    def test_quiet_run_ends_with_its_helpers(self):
        helper = ("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); "
                  "time.sleep(60)")
        pid_file = self.folder / "helper"
        result = self.run_cli("--quiet-timeout", "1", "--", "/bin/sh", "-c",
                              '"$0" -c "$1" & echo $! > "$2"; wait', sys.executable, helper, str(pid_file))
        body = self.report(result)
        self.assertEqual((body["status"], body["groupOutcome"], body["signals"], body["stateConfirmation"]),
                         ("stalled", "killed", ["SIGTERM", "SIGKILL"], "not-applicable"))
        self.assertEqual((body["quietSource"], body["wallSource"], body["wallTimeoutSeconds"]),
                         ("cli", "default", 1800))
        self.assertEqual((result.stdout, body["stdoutTail"]), ("up\n", "up\n"))
        helper_pid = int(pid_file.read_text())
        self.assertTrue(wait_until(lambda: process_is_ended(helper_pid), seconds=4.0))

    def test_results_without_a_timeout_stay(self):
        for args, code in ((("--", "/bin/sh", "-c", "exit 124"), 124), (("--", "/bin/sh", "-c", "exit 3"), 3),
                           (("--command", "echo a | cat; exit 5"), 5), (("--", "/nonexistent/tool"), 127),
                           (("--quiet-timeout", "0", "--wall-timeout", "0", "--", "/nonexistent/tool"), 127)):
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertNotIn("T3_TEST_GATE", result.stderr)

    def test_invalid_limit_starts_nothing(self):
        (self.folder / ".config/t3-workflow").mkdir(parents=True)
        policy = self.folder / ".config/t3-workflow/test-policy.json"
        for args, text, place in ((("--quiet-timeout", "x"), "{}", "--quiet-timeout"),
                                  ((), '{"v":1,"wallTimeoutSeconds":true}', "wallTimeoutSeconds in")):
            policy.write_text(text)
            result = self.run_cli(*args, "--", "/usr/bin/touch", str(self.folder / "started"))
            self.assertEqual(result.returncode, 1)
            self.assertIn(f"t3-test-gate: TIMEOUT_CONFIG_INVALID: {place}", result.stderr)
            self.assertFalse((self.folder / "started").exists())

    def test_disabled_limits_keep_the_session_of_the_caller(self):
        show = ("-c", "import os; print(os.getsid(0) == os.getpid())")
        for flags, is_own in ((("--quiet-timeout", "0", "--wall-timeout", "0"), "False"), ((), "True")):
            self.assertEqual(self.run_cli(*flags, "--", sys.executable, *show).stdout.strip(), is_own)

    def start(self, *args, **options):
        process = subprocess.Popen(self.arguments(*args), env=self.env, cwd=self.folder, **options)
        self.addCleanup(lambda: [process.kill(), process.wait()] if process.poll() is None else None)
        return process

    def test_hangup_reaches_the_command_except_under_nohup(self):
        """D8"""
        ready = self.folder / "ready"
        script = ("import os, pathlib, signal, sys, time; signal.signal(signal.SIGHUP, lambda *_: os._exit(9)); "
                  "pathlib.Path(sys.argv[1]).touch(); time.sleep(float(sys.argv[2]))")
        for handler, seconds, code in ((signal.SIG_DFL, "30", 9), (signal.SIG_IGN, "1", 0)):
            with self.subTest(handler=handler):
                ready.unlink(missing_ok=True)
                process = self.start("--", sys.executable, "-c", script, str(ready), seconds,
                                     preexec_fn=lambda: signal.signal(signal.SIGHUP, handler))
                self.assertTrue(wait_until(ready.exists))
                process.send_signal(signal.SIGHUP)
                self.assertEqual(process.wait(20), code)

    def test_standing_reader_changes_neither_the_result_nor_the_quiet_time(self):
        """D3: nobody reads, the command writes all the time, and the exit neither hangs nor aborts."""
        flood = ("import sys, time\nend = time.monotonic() + 3\n"
                 "while time.monotonic() < end: sys.stdout.write('x' * 4096)")
        for source, code in ((flood + "\nsys.exit(6)", 6), (flood.replace("+ 3", "+ 60"), 124)):
            with self.subTest(code=code):
                notes = self.folder / "notes"
                with notes.open("wb") as err:
                    process = self.start("--quiet-timeout", "1", "--wall-timeout", "5", "--", sys.executable, "-c",
                                         source, stdout=subprocess.PIPE, stderr=err)
                    try:
                        self.assertEqual(process.wait(30), code, notes.read_text())
                    finally:
                        process.stdout.close()
                text = notes.read_text()
                self.assertIn('"droppedBytes":{"stdout":', text)
                self.assertEqual("[T3_TEST_GATE_OUTPUT_DROPPED]" in text, code == 6)
                if code == 124:
                    self.assertIn('"status":"timed_out"', text)

    def test_endless_producer_ends_with_its_reader(self):
        """C8: as in `t3-test-gate.py run -- yes | head -1`."""
        process = self.start("--wall-timeout", "30", "--", "/usr/bin/yes", stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        self.addCleanup(process.stderr.close)
        began = time.monotonic()
        self.assertEqual(process.stdout.readline(), b"y\n")
        process.stdout.close()
        self.assertNotIn(process.wait(20), (0, 124))
        self.assertLess(time.monotonic() - began, 15)
        self.assertNotIn(b"T3_TEST_GATE", process.stderr.read())

    def test_full_stderr_does_not_hold_the_start(self):
        import fcntl
        source, target = os.pipe()
        self.addCleanup(os.close, source)
        self.addCleanup(os.close, target)
        fcntl.fcntl(target, fcntl.F_SETFL, fcntl.fcntl(target, fcntl.F_GETFL) | os.O_NONBLOCK)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(target, b"x" * 4096)
        os.set_blocking(target, True)
        process = self.start("--wall-timeout", "1", "--", sys.executable, "-c", "import time; time.sleep(30)",
                             stdout=subprocess.DEVNULL, stderr=target)
        self.assertEqual(process.wait(20), 124)


class ManagedRun(support.GateFixture, unittest.TestCase):
    """A final-gate run of the real command line that reaches a limit."""

    def setUp(self):
        super().setUp()
        self.python = [sys.executable, "-B", "-c"]

    def report(self, result):
        self.assertEqual(result.returncode, 124, result.stderr)
        line, = [line for line in result.stderr.splitlines() if line.startswith("[T3_TEST_GATE_TIMEOUT] ")]
        return json.loads(line.split(" ", 1)[1])

    def test_record_and_diagnosis(self):
        """D7: the record stays in `status` and the diagnosis takes its timeout along."""
        self.ok(self.unlock())
        result = self.tg("run", "--quiet-timeout", "1", "--", *self.python,
                         "import time; print('up', flush=True); time.sleep(60)")
        body = self.report(result)
        self.assertEqual((body["status"], body["groupOutcome"], body["stateConfirmation"], body["stdoutTail"]),
                         ("stalled", "terminated", "confirmed", "up\n"))
        self.assertNotIn("recovery", body)
        self.assertIn("[T3_TEST_GATE_FINAL_FAILURE]", result.stderr)
        self.assertNotIn("Because prior focused tests passed", result.stderr)
        self.assertNotIn("flaky-or-env", result.stderr)
        status = self.status()
        row, = status["timedOutRuns"]
        gate = support.read_gate(self.host_wt)
        pending = gate["pendingFailureDiagnosis"]
        self.assertEqual((gate["activeRun"], gate["lease"], pending["exitCode"], pending["timeoutStatus"]),
                         (None, None, 124, "stalled"))
        self.assertTrue(pending["outputEvidenceDigest"])
        self.assertEqual(row["runId"], pending["runId"])
        cause = ("record-failure-cause", "--summary", "it hung", "--prevention", "a limit", "--category")
        refused = self.tg(*cause, "invocation-error", "--corrected-command", "echo suite-red")
        self.assertNotEqual(refused.returncode, 0)
        self.ok(self.tg(*cause, "flaky-or-env"))
        gate = support.read_gate(self.host_wt)
        self.assertEqual([gate["failureHistory"][-1][key] for key in ("timeoutStatus", "timeout")],
                         [pending["timeoutStatus"], pending["timeout"]])
        self.assertEqual(self.status()["timedOutRuns"], [row])

    def test_activity_is_visible_and_a_queue_gets_its_guidance(self):
        self.ok(self.unlock())
        source = ("import sys, time; time.sleep(60 * (sys.stderr.write('[xcodebuild-guard] waiting for build slot "
                  "waited=5s\\n') and 1))")
        runner = self.start([sys.executable, "-B", str(CLI), "run", "--quiet-timeout", "1", "--wall-timeout", "8", "--",
                             *self.python, source])
        self.wait_for(lambda: ((support.read_gate(self.host_wt)["activeRun"] or {}).get("watch") or {})
                      .get("activity") == "lock-wait")
        output = runner.communicate(timeout=30)
        body = self.report(SimpleNamespace(returncode=runner.returncode, stderr=output[1]))
        self.assertEqual((body["status"], body["activityAtTrigger"], body["lockWaitedSeconds"]),
                         ("timed_out", "lock-wait", 5))
        self.assertIn("If the run was still waiting", output[1])

    def test_limits_are_no_part_of_the_suite(self):
        keys = []
        for flags in (("--wall-timeout", "50"), ("--quiet-timeout", "0", "--wall-timeout", "0")):
            self.ok(self.unlock())
            result = self.tg("run", *flags, "--", *self.python, "raise SystemExit(3)")
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertEqual("[T3_TEST_GATE_WARNING]" in result.stderr, flags[0] == "--quiet-timeout")
            keys.append(support.read_gate(self.host_wt)["pendingFailureDiagnosis"]["commandHash"])
            self.ok(self.tg("record-failure-cause", "--category", "flaky-or-env", "--summary", "x",
                            "--prevention", "x"))
        self.assertEqual(keys[0], keys[1])


if __name__ == "__main__":
    unittest.main()
