"""Timeouts of `t3-test-gate.py run`: the limits, the observed activity, the bounded output and the report.

A monotonic clock decides every deadline. UTC times are only for the record. The module signals nothing and writes no
state: `stale_run` ends a group and `test_gate` stores the record.
"""
from collections import deque, namedtuple
from datetime import datetime, timezone
import os
import re
import threading
import time
import unicodedata

from communication.contracts import encode
from platform_compat import is_broken_pipe_error

# The largest integer that JSON readers keep exact. The schema and the Perl validator have the same limit.
MAX_SAFE_INT = 2**53 - 1
LIMIT_SECONDS = 86400
CLI, ENV, USER_PROJECT, REPOSITORY, USER_DEFAULT, DEFAULT = (
    "cli", "env", "user-project", "repository", "user-default", "default")
RUNNING, LOCK_WAIT = "running", "lock-wait"
STALLED, TIMED_OUT = "stalled", "timed_out"
EXIT_CODE = 124

# The guard sends a heartbeat each 60 seconds. This survives one lost heartbeat and does not follow the quiet limit.
LOCK_WAIT_SECONDS = 150.0
# How long an unfinished line can look like a guard line before its bytes count as ordinary output.
PARTIAL_SECONDS = 1.0
LINE_BYTES = 4096
TAIL_BYTES = 2048

Dimension = namedtuple("Dimension", "policy_key flag variable")
QUIET = Dimension("quietTimeoutSeconds", "--quiet-timeout", "T3_TEST_GATE_QUIET_TIMEOUT")
WALL = Dimension("wallTimeoutSeconds", "--wall-timeout", "T3_TEST_GATE_WALL_TIMEOUT")
# Seconds, 0 for a disabled timer, and where each limit comes from.
Limits = namedtuple("Limits", "quiet wall quiet_source wall_source")
# One policy layer: its source, its place for people and its content.
Layer = namedtuple("Layer", "source place values")


# ---- limits ----
def _refuse(place, value):
    shown = repr(value)
    raise ValueError(f"TIMEOUT_CONFIG_INVALID: {place} must be a whole number of seconds from 0 to {LIMIT_SECONDS} "
                     f"(0 disables this timeout), got {shown if len(shown) <= 60 else shown[:57] + '...'}")


def _from_text(text, place):
    digits = text.lstrip("0") or "0"
    if not re.fullmatch("[0-9]+", text) or len(digits) > 5 or int(digits) > LIMIT_SECONDS:
        _refuse(place, text)
    return int(digits)


def resolve_limits(layers, *, quiet=None, wall=None, environ=None):
    """The Limits from the flags `quiet` and `wall`, the environment and `layers`, the strongest layer last.

    Every given value is checked, also one that a stronger source replaces."""
    environ = os.environ if environ is None else environ
    found = []
    for dimension, flag in ((QUIET, quiet), (WALL, wall)):
        value = source = None
        for layer in layers:
            if dimension.policy_key in layer.values:
                value, source = layer.values[dimension.policy_key], layer.source
                if type(value) is not int or not 0 <= value <= LIMIT_SECONDS:
                    _refuse(f"{dimension.policy_key} in {layer.place}", value)
        for text, place, origin in ((environ.get(dimension.variable), dimension.variable, ENV),
                                    (flag, dimension.flag, CLI)):
            if text is not None:
                value, source = _from_text(text, place), origin
        found.append((value, source))
    (quiet, quiet_source), (wall, wall_source) = found
    return Limits(quiet, wall, quiet_source, wall_source)


# ---- activity ----
_WAIT_TEXT = b"[xcodebuild-guard] waiting for build slot"
_STALL_TEXT = b"[xcodebuild-guard] WARNING: lock holder pid="
_WAIT_LINE = re.compile(re.escape(_WAIT_TEXT) + rb"(?!\w)")
_STALL_LINE = re.compile(re.escape(_STALL_TEXT) + rb"(\S*) appears STALLED(?!\w)")
_WAITED = re.compile(rb"\bwaited=([0-9]+)s")


def _safe_int(digits, least):
    """The number of these digits, or None outside the range that the state can hold."""
    if not digits.isdigit() or len(digits.lstrip(b"0")) > 16:
        return None
    return int(digits) if least <= int(digits) <= MAX_SAFE_INT else None


def _milliseconds(seconds):
    return min(max(0, int(seconds * 1000)), MAX_SAFE_INT)


def _utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RunWatch:
    """The activity and the deadlines of one run. Reader threads feed it, the supervisor asks it."""

    def __init__(self, limits, *, clock=time.monotonic, epoch=time.time):
        self.limits, self.clock, self._epoch = limits, clock, epoch
        self._lock = threading.Lock()
        self._started = self._last_progress = None
        self._lock_wait_until = self._lock_wait_since = None
        # Where the last finished lock-wait ended. The quiet time begins there at the earliest.
        self._closed_until = None
        self._protected = 0.0
        self._progress_after_wait = False
        self._times, self._waited, self._stalls, self._stalled_pid = {}, None, 0, None
        # The current line of stderr. `_kind` is None as long as it can still become a guard line.
        self._line, self._kind, self._partial_since = bytearray(), None, None
        # How many first observations deserve an early publication.
        self.urgent = 0
        self.frozen = None

    def start(self):
        with self._lock:
            self._started = self._last_progress = self.clock()
            self._note("executionStartedAt")

    def _note(self, name, later=0.0):
        self._times[name] = self._epoch() + later

    # -- output --
    def feed(self, chunk, *, is_stderr):
        if not chunk:
            return
        with self._lock:
            now = self.clock()
            self._advance(now)
            self._note("lastOutputAt")
            if is_stderr:
                self._read_lines(chunk, now)
            else:
                self._progress(now)

    def _progress(self, now):
        # An active lock-wait stays. The bytes can come from a helper beside the command that waits.
        self._last_progress = now if self._last_progress is None else max(self._last_progress, now)
        self._note("lastProgressAt")
        self._progress_after_wait = "lastLockWaitAt" in self._times

    def _read_lines(self, chunk, now):
        rest = chunk
        while rest:
            piece, newline, rest = rest.partition(b"\n")
            if self._kind is None:
                self._line += piece[:LINE_BYTES - len(self._line)]
                can_be_guard = any(text.startswith(self._line) or self._line.startswith(text)
                                   for text in (_WAIT_TEXT, _STALL_TEXT))
                if newline or not can_be_guard or len(self._line) >= LINE_BYTES:
                    self._kind = self._classify(now)
                elif self._partial_since is None:
                    self._partial_since = now
            elif self._kind == "ordinary":
                self._progress(now)
            if newline:
                self._line, self._kind, self._partial_since = bytearray(), None, None

    def _classify(self, now):
        line, self._partial_since = bytes(self._line), None
        stalled = _STALL_LINE.match(line)
        if stalled:
            self.urgent += not self._stalls
            self._stalls += 1
            self._stalled_pid = _safe_int(stalled.group(1), 1)
            self._note("lastHolderStalledAt")
            return "guard"
        if not _WAIT_LINE.match(line):
            self._progress(now)
            return "ordinary"
        self.urgent += "lastLockWaitAt" not in self._times
        if self._lock_wait_until is None:
            self._lock_wait_since = now
        self._lock_wait_until = now + LOCK_WAIT_SECONDS
        self._progress_after_wait = False
        waited = _WAITED.search(line)
        self._waited = waited and _safe_int(waited.group(1), 0)
        self._note("lastLockWaitAt")
        self._note("lockWaitExpiresAt", LOCK_WAIT_SECONDS)
        return "guard"

    # -- deadlines --
    def _advance(self, now):
        """Apply what the passing time alone changes."""
        if self._partial_since is not None and now - self._partial_since >= PARTIAL_SECONDS:
            if _WAIT_LINE.match(self._line) or _STALL_LINE.match(self._line):
                self._kind = self._classify(now)  # Only its end is missing.
            else:
                self._progress(self._partial_since)  # The line can still become a heartbeat.
                self._partial_since = None
        if self._lock_wait_until is not None and now >= self._lock_wait_until:
            self._protected += self._lock_wait_until - self._lock_wait_since
            self._closed_until, self._lock_wait_until = self._lock_wait_until, None

    def _deadlines(self):
        wall = self._started + self.limits.wall if self.limits.wall else None
        quiet = None
        if self.limits.quiet:
            quiet = self.limits.quiet + max(moment for moment in (
                self._last_progress, self._closed_until, self._lock_wait_until) if moment is not None)
            if self._partial_since is not None:
                quiet = max(quiet, self._partial_since + PARTIAL_SECONDS)
        return wall, quiet

    def _status(self, now):
        wall, quiet = self._deadlines()  # The earlier one counts, also when a late look finds both expired.
        if wall is not None and now >= wall and (quiet is None or wall <= quiet):
            return TIMED_OUT
        return STALLED if quiet is not None and now >= quiet else None

    def remaining(self):
        """Seconds until the next deadline, at least 0. None without one. New output can only move it back."""
        with self._lock:
            now = self.clock()
            self._advance(now)
            moments = [moment for moment in self._deadlines() if moment is not None]
            return max(0.0, min(moments) - now) if moments else None

    def expired(self):
        """The status that a deadline gives now, or None. Nothing is frozen."""
        with self._lock:
            now = self.clock()
            self._advance(now)
            return self._status(now)

    def freeze(self):
        """Keep the first expired deadline with all observations of this moment. Returns termination fields or None."""
        with self._lock:
            now = self.clock()
            self._advance(now)
            status = self._status(now)
            if self.frozen is None and status:
                watch = self._snapshot(now)
                self.frozen = (watch, {
                    "status": status, "triggeredAt": _utc(self._epoch()),
                    "elapsedMs": _milliseconds(now - self._started),
                    "quietMs": _milliseconds(now - self._last_progress),
                    "lockWaitProtectedMs": watch["lockWaitProtectedMs"], "activityAtTrigger": watch["activity"],
                    "progressAfterLastLockWait": watch["progressAfterLastLockWait"]})
            return self.frozen and dict(self.frozen[1])

    def snapshot(self):
        """`activeRun.watch` of this moment, or of the moment at which a deadline won."""
        with self._lock:
            if self.frozen:
                return dict(self.frozen[0])
            now = self.clock()
            self._advance(now)
            return self._snapshot(now)

    def _snapshot(self, now):
        waits = self._lock_wait_until is not None
        protected = self._protected + (now - self._lock_wait_since if waits else 0.0)
        found = {"quietTimeoutSeconds": self.limits.quiet, "wallTimeoutSeconds": self.limits.wall,
                 "quietSource": self.limits.quiet_source, "wallSource": self.limits.wall_source,
                 "activity": LOCK_WAIT if waits else RUNNING, "lockWaitProtectedMs": _milliseconds(protected),
                 "progressAfterLastLockWait": self._progress_after_wait,
                 **{name: _utc(moment) for name, moment in self._times.items()}}
        if self._waited is not None:
            found["lockWaitedSeconds"] = self._waited
        if self._stalls:
            found["holderStalledCount"] = min(self._stalls, MAX_SAFE_INT)
        if self._stalled_pid is not None:
            found["lastHolderStalledPid"] = self._stalled_pid
        return found


# ---- output ----
def _fileno(stream):
    try:
        return stream.fileno()
    except (AttributeError, OSError, ValueError):
        return None


class BoundedFdWriter:
    """Writes one stream of this process through a bounded queue and one daemon thread.

    The thread uses the file descriptor, so a blocked write holds no lock of a Python stream and cannot stop the exit.
    As long as the reader of the stream is alive nothing is lost. Behind one that stands still, the oldest output goes
    first and is counted. A notice of the gate itself is never dropped for output."""

    CHUNKS, BYTES, CHUNK_BYTES = 256, 1 << 20, 4096

    def __init__(self, stream, *, clock=time.monotonic):
        self._stream, self._clock = stream, clock
        try:
            stream.flush()  # Once and outside the thread. The Python buffer stays empty after this.
        except (AttributeError, OSError, ValueError):
            pass
        self._fd = _fileno(stream)
        self.enqueue_wait = 0.25
        self.dropped = 0
        self._queue, self._size = deque(), 0
        self._busy = (0, False)  # What the thread still has to write of its chunk, and whether that is a notice.
        self._changed = threading.Condition()
        self._progress_at, self._dropped_at = clock(), None
        self.is_closed_outside = False
        self._thread = None

    def limit_wait(self, quiet):
        """A full queue never holds a reader long enough to cost the run its quiet limit."""
        self.enqueue_wait = min(0.25, quiet / 4) if quiet else 0.25

    def write(self, data, *, is_notice=False):
        raw = data.encode("utf-8", "backslashreplace") if isinstance(data, str) else bytes(data)
        if self._fd is None:
            self._write_in_memory(raw)
        elif raw:
            with self._changed:
                if self._thread is None:
                    self._thread = threading.Thread(target=self._work, daemon=True)
                    self._thread.start()
                self._put(raw, is_notice)
        return len(data)

    def flush(self):
        """Every write is on its way already."""

    def _write_in_memory(self, raw):
        try:
            target = getattr(self._stream, "buffer", None)
            target.write(raw) if target is not None else self._stream.write(raw.decode("utf-8", "replace"))
            self._stream.flush()
        except (AttributeError, OSError, ValueError):
            pass

    def _has_room(self, size):
        return len(self._queue) < self.CHUNKS and self._size + size <= self.BYTES

    def _put(self, raw, is_notice):
        if self.is_closed_outside:
            return
        last = self._queue[-1] if self._queue else None
        if (last and last[1] == is_notice and len(last[0]) + len(raw) <= self.CHUNK_BYTES
                and self._size + len(raw) <= self.BYTES):
            last[0].extend(raw)  # Many short lines must not use up the number of chunks.
            self._size += len(raw)
            return
        # A reader that took nothing since the last drop gets no second wait.
        if self._dropped_at is None or self._progress_at > self._dropped_at:
            self._changed.wait_for(lambda: self._has_room(len(raw)), self.enqueue_wait)
        while not self._has_room(len(raw)):
            oldest = next((entry for entry in self._queue if not entry[1]), None)
            self._dropped_at = self._clock()
            if oldest is None:
                if not is_notice:
                    self.dropped += len(raw)
                    return
                break
            self._queue.remove(oldest)
            self._size -= len(oldest[0])
            self.dropped += len(oldest[0])
        self._queue.append((bytearray(raw), is_notice))
        self._size += len(raw)
        self._changed.notify_all()

    def _work(self):
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._queue)
                data, is_notice = self._queue.popleft()
                self._size -= len(data)
                self._busy = (len(data), is_notice)
                self._changed.notify_all()
            rest = memoryview(data)
            while rest:
                try:
                    rest = rest[os.write(self._fd, rest):]
                except BlockingIOError:
                    time.sleep(0.01)  # Somebody else made this descriptor non-blocking. Its mode is not ours.
                    continue
                except OSError as exc:
                    with self._changed:
                        # Nobody reads any more, as behind `| head`. That is no loss to report.
                        if is_broken_pipe_error(exc, closed_pipe_context=True):
                            self.is_closed_outside, self._queue, self._size = True, deque(), 0
                        else:
                            self.dropped += len(rest)
                    rest = rest[:0]
                with self._changed:
                    self._busy = (len(rest), is_notice)
                    self._progress_at = self._clock()
                    self._changed.notify_all()

    def pending(self, *, with_notices):
        with self._changed:
            busy, is_notice = self._busy
            return (busy if with_notices or not is_notice else 0) + sum(
                len(data) for data, notice in self._queue if with_notices or not notice)

    def abandon(self, *, with_notices):
        """Give up what is not written yet, and count it."""
        with self._changed:
            busy, is_notice = self._busy
            if with_notices or not is_notice:
                self.dropped += busy
                self._busy = (0, is_notice)
            kept = deque(entry for entry in self._queue if entry[1] and not with_notices)
            self.dropped += self._size - sum(len(data) for data, _ in kept)
            self._queue, self._size = kept, sum(len(data) for data, _ in kept)

    def progress_at(self):
        with self._changed:
            return self._progress_at


def drain(writers, *, cap, stall, with_notices=False, clock=time.monotonic, sleep=time.sleep):
    """Wait until the writers are done: `cap` seconds at most, and `stall` seconds for one that writes nothing."""
    began, waiting = clock(), list(writers)
    while waiting:
        now = clock()
        for writer in list(waiting):
            if not writer.pending(with_notices=with_notices):
                waiting.remove(writer)
            elif now - began >= cap or now - max(began, writer.progress_at()) >= stall:
                writer.abandon(with_notices=with_notices)
                waiting.remove(writer)
        if waiting:
            sleep(0.003)


# ---- report ----
# What a holder runs can name anything, so only the numbers of a guard line go into the report.
_GUARD_DETAILS = re.compile(r"^(\[xcodebuild-guard\] (?:waiting for build slot|WARNING: lock holder pid=\S* appears "
                            r"STALLED))(?!\w)(?:.*?(\bwaited=[0-9]+s))?.*$", re.M)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _printable(text):
    """Line feeds and tabs stay. Every other control or format character is spelled out."""
    return "".join(char if char in "\n\t" or unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Zl", "Zp")
                   else f"\\u{ord(char):04x}" for char in text)


def _bounded(text, limit):
    return text.encode("utf-8", "replace")[-limit:].decode("utf-8", "ignore")


def safe_tail(tail, total):
    """The end of a stream for the report, redacted before it is cut. `total` is the size of the whole stream."""
    from policy import invocation_error
    text = bytes(tail).decode("utf-8", "replace")
    if total > len(tail):
        # A cut line can begin inside a secret, where no pattern finds it.
        _, newline, text = text.partition("\n")
        text = text if newline else "[a long line without its beginning is left out]"
    text = _ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = _GUARD_DETAILS.sub(lambda found: found.group(1) + (f" ({found.group(2)})" if found.group(2) else ""), text)
    return _bounded(_printable(invocation_error._redact_bounded_text(text)), TAIL_BYTES)


def report_line(termination, watch, *, outcome, signals, processes, tails, confirmation, error=None, dropped=None,
                recovery=None):
    """The one line `[T3_TEST_GATE_TIMEOUT] {...}` about an ended or incomplete run."""
    from policy import invocation_error
    guard = ("lastLockWaitAt", "lockWaitExpiresAt", "lockWaitedSeconds", "lastHolderStalledAt", "holderStalledCount",
             "lastHolderStalledPid")
    body = {key: termination[key] for key in ("status", "triggeredAt", "activityAtTrigger", "progressAfterLastLockWait",
                                              "elapsedMs", "quietMs", "lockWaitProtectedMs")}
    body.update({key: watch[key] for key in ("quietTimeoutSeconds", "wallTimeoutSeconds", "quietSource", "wallSource",
                                             *guard) if key in watch})
    body.update(lockWaitProtectedBasis="inferred from heartbeats", signals=list(signals), groupOutcome=outcome,
                stateConfirmation=confirmation, stdoutTail=tails[0], stderrTail=tails[1],
                processes=[{**row, "comm": _printable(invocation_error.redact_and_bound(row["comm"]))}
                           for row in processes or ()][:64])
    if processes is None:
        body["processesUnavailable"] = True
    if error:
        body["persistenceError"] = _bounded(_printable(invocation_error.redact_and_bound(error)), 400)
    if dropped:
        body["droppedBytes"] = dropped
    if recovery:
        body["recovery"] = recovery
    return f"[T3_TEST_GATE_TIMEOUT] {encode(body)}\n"


def guidance(termination, watch):
    """What to look at after a timeout of a final-gate run. The guard reports no acquisition of a slot, so a heartbeat
    never proves that the command still waited."""
    seconds = termination["lockWaitProtectedMs"] // 1000
    look = "the tail logs and the process tree in [T3_TEST_GATE_TIMEOUT]"
    inferred = f"Heartbeats of the build guard held back the quiet timeout for about {seconds} s (inferred)."
    if termination["activityAtTrigger"] != LOCK_WAIT:
        return f"Inspect {look} to find what the command was doing.\n" + (
            f"As context only: {inferred}\n" if termination["lockWaitProtectedMs"] else "")
    if termination["progressAfterLastLockWait"]:
        return (f"A recent lock-wait heartbeat was followed by other output. {inferred} Take both as context only and "
                f"inspect {look}.\n")
    return (f"A lock-wait heartbeat was still recent when the limit ended. {inferred} This is recent queue evidence, "
            "no proof, because the guard does not report when it gets a slot.\n"
            "- If the run was still waiting for a build slot, inspect the lock holder and CoreSimulator, adjust "
            f"--wall-timeout if serialized builds legitimately exceed {watch['wallTimeoutSeconds']} s, and consider "
            "--category flaky-or-env.\n"
            f"- If it acquired the slot silently, inspect {look}.\n")
