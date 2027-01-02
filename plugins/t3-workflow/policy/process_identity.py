"""Ownership proof for a recorded managed run, and the one verified group signal.

A process ID can be reused, so a recorded ID alone proves nothing. A start identity is an opaque string that belongs
to one process of one boot. It stays the same over `exec`.
"""
from collections import namedtuple
import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

from platform_compat import evaluate_windows_observation, is_windows

OWNED_LIVE, PROVEN_GONE, UNKNOWN = "owned-live", "proven-gone", "unknown"
MEMBER_LIMIT = 64
SNAPSHOT_SECONDS = 5.0

# One process of a snapshot. `stat` is the state column of ps.
Process = namedtuple("Process", "ppid pgid uid stat")

# `status` is OWNED_LIVE, PROVEN_GONE or UNKNOWN. `reused` tells that a recorded ID is held by another process.
# `members` are the verified members of the group as (pid, start identity). `reason` is one sentence for people.
# `is_pending` is only for UNKNOWN: the runner can still live and its command does not, so the run is about to start
# or to settle by itself. `group_ended` tells that no process of the group is left, also while the runner lives.
Observation = namedtuple("Observation", "status reused members reason is_pending group_ended", defaults=(False, False))

DARWIN, LINUX = "darwin-bsdinfo:", "linux-proc:"
PROC_PIDTBSDINFO = 3
# struct proc_bsdinfo of <sys/proc_info.h>. The last two members are the start time in seconds and microseconds.
BSDINFO = struct.Struct("=12I16s32s5Ii2Q")
BSDINFO_PGID = 15


def parse_snapshot(text):
    """{pid: Process} of `ps -A -o pid=,ppid=,pgid=,uid=,stat=`, or None if a line is not readable."""
    found = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        try:
            pid, ppid, pgid, uid = map(int, fields[:4])
            found[pid] = Process(ppid, pgid, uid, fields[4])
        except (ValueError, IndexError):
            return None
    return found or None


def parse_rows(text, pgid):
    """The living processes of one group, at most MEMBER_LIMIT, from the columns that `group_rows` asks for.

    `comm` is the name of the executable. Arguments are never read, because they can hold secrets."""
    rows = []
    for line in text.splitlines():
        fields = line.split(None, 6)
        if len(fields) == 7 and fields[2] == str(pgid) and not fields[5].startswith("Z") and len(rows) < MEMBER_LIMIT:
            try:
                rows.append({"pid": int(fields[0]), "ppid": int(fields[1]), "pgid": pgid, "elapsed": fields[3],
                             "cpu": fields[4], "state": fields[5], "comm": os.path.basename(fields[6].strip())[:64]})
            except ValueError:
                continue
    return rows


def parse_bsdinfo(data):
    """(start identity, process group), or None."""
    if len(data) != BSDINFO.size:
        return None
    fields = BSDINFO.unpack(data)
    seconds, microseconds = fields[-2:]
    return (f"{DARWIN}{seconds}.{microseconds:06d}", fields[BSDINFO_PGID]) if seconds else None


def parse_proc_stat(text, boot_id):
    """(start identity, process group), or None.

    The name in the second field can contain spaces and brackets, so the fields count from its last bracket."""
    fields = text.rpartition(")")[2].split()
    if len(fields) < 20 or not (fields[2].isdigit() and fields[19].isdigit()) or not boot_id.strip():
        return None
    return f"{LINUX}{boot_id.strip()}:{fields[19]}", int(fields[2])


class System:
    """What the proof reads from the operating system, and the only place that sends a signal. Tests subclass it."""

    def own_pid(self):
        return os.getpid()

    def own_pgid(self):
        return os.getpgrp()

    def own_uid(self):
        return os.getuid()

    def start_identity(self, pid):
        """Opaque start identity of a readable process, else None."""
        found = self.start_and_group(pid)
        return found and found[0]

    def start_and_group(self, pid):
        """(start identity, process group) of a readable process from one record of the system, else None.

        Two reads would leave a gap in which the process can change its group or end."""
        try:
            if sys.platform == "darwin":
                buffer = ctypes.create_string_buffer(BSDINFO.size)
                size = _libsystem().proc_pidinfo(pid, PROC_PIDTBSDINFO, ctypes.c_uint64(0), buffer, BSDINFO.size)
                return parse_bsdinfo(buffer.raw[:size]) if size > 0 else None
            if sys.platform.startswith("linux"):
                boot_id = _boot_id()
                return parse_proc_stat(Path(f"/proc/{int(pid)}/stat").read_text(errors="replace"), boot_id)
        except (OSError, AttributeError, ValueError, ctypes.ArgumentError):
            pass
        return None

    def start_time(self, identity):
        """Seconds since the epoch at which the process of this identity started, else None."""
        try:
            if identity.startswith(DARWIN):
                seconds, microseconds = identity[len(DARWIN):].split(".")
                return int(seconds) + int(microseconds) / 1_000_000
            if identity.startswith(LINUX) and identity.split(":")[1] == _boot_id():
                return self.boot_time() + int(identity.rsplit(":", 1)[1]) / os.sysconf("SC_CLK_TCK")
        except (OSError, AttributeError, ValueError, TypeError):
            pass
        return None

    def boot_time(self):
        """Seconds since the epoch at which the system booted, else None."""
        try:
            if sys.platform == "darwin":
                value = (ctypes.c_int64 * 2)()
                size = ctypes.c_size_t(ctypes.sizeof(value))
                if _libsystem().sysctlbyname(b"kern.boottime", value, ctypes.byref(size), None, ctypes.c_size_t(0)):
                    return None
                return float(value[0]) or None
            # The start ticks of /proc count on this clock.
            return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
        except (OSError, AttributeError):
            return None

    def snapshot(self, timeout=None):
        """Every process as {pid: Process}, or None when the list is not complete."""
        listed = _list_processes("pid=,ppid=,pgid=,uid=,stat=", timeout)
        return None if listed is None else parse_snapshot(listed)

    def group_rows(self, pgid, timeout=None):
        """The processes of a group for a report, or None without a readable list. It proves nothing."""
        listed = _list_processes("pid=,ppid=,pgid=,etime=,time=,stat=,ucomm=", timeout)
        return None if listed is None else parse_rows(listed, pgid)

    def is_absent(self, number, *, is_group=False):
        """Whether no process has this ID, or no process is in this group. Only this answer of the system proves it.

        It needs no process list, and signal 0 is only a question. A zombie is not absent yet."""
        if number <= 0:
            return True
        if is_group and number == 1:
            return False  # killpg(1) would ask about every process.
        try:
            (os.killpg if is_group else os.kill)(number, 0)
        except ProcessLookupError:
            return True
        except (OSError, OverflowError):
            pass
        return False

    def session(self, pid):
        try:
            return os.getsid(pid)
        except OSError:
            return None

    def killpg(self, pgid, signum):
        os.killpg(pgid, signum)

    def is_run_absent(self, run):
        """Run-aware group absence check (POSIX delegates to `is_absent(pgid, is_group=True)`)."""
        return self.is_absent((run or {}).get("pgid") or 0, is_group=True)

    def run_group_rows(self, run, timeout=None):
        """Run-aware process list for timeout reports (POSIX delegates to `group_rows`)."""
        return self.group_rows((run or {}).get("pgid") or 0, timeout)

    def observe_run(self, run, *, members=(), timeout=None):
        """Optional OS-native override for `observe()`. Returns Observation or None to use POSIX logic."""
        return None

    def signal_verified_group(self, run, signum, *, members=(), timeout=None):
        """Prove ownership and deliver `signum`. Returns `(Observation, delivery_status)`."""
        observation = observe(run, members=members, system=self, timeout=timeout)
        if observation.status != OWNED_LIVE:
            return observation, "not_attempted"
        try:
            self.killpg(run["pgid"], signum)
        except OSError:
            # The group ended after the proof. The next observation tells.
            pass
        return observation, "delivered"

    def monotonic(self):
        return time.monotonic()

    def sleep(self, seconds):
        time.sleep(seconds)


class WindowsSystem(System):
    """Native Windows backend using Toolhelp snapshots, TokenUser SIDs, and verified Job Objects."""

    def own_pgid(self):
        return os.getpid()

    def own_uid(self):
        from platform_compat import _win32_security
        return _win32_security.win32_current_user_sid()

    def start_identity(self, pid):
        from platform_compat import _win32_process
        return _win32_process.win32_process_start_identity(pid)

    def start_and_group(self, pid):
        ident = self.start_identity(pid)
        return (ident, pid) if ident else None

    def snapshot(self, timeout=None):
        from platform_compat import _win32_process
        snap = _win32_process.win32_process_snapshot()
        if not snap:
            return None
        return {pid: Process(ppid, pid, _win32_process.win32_process_owner_sid(pid), "R")
                for pid, (ppid, _exe) in snap.items()}

    def is_absent(self, number, *, is_group=False):
        if number <= 0:
            return True
        if is_group:
            return False  # Bare pgid-only queries fail closed on Windows (require job-backed run).
        from platform_compat import _win32_process
        snap = _win32_process.win32_process_snapshot()
        return bool(snap is not None and os.getpid() in snap and number not in snap)

    def is_run_absent(self, run):
        return self.observe_run(run or {}).group_ended

    def run_group_rows(self, run, timeout=None):
        from platform_compat import _win32_process
        return _win32_process.win32_group_rows(run, timeout=timeout)

    def observe_run(self, run, *, members=(), timeout=None):
        from platform_compat import _win32_process
        facts = _win32_process.build_windows_observe_facts(run)
        status, reused, group_ended, is_pending, reason = evaluate_windows_observation(facts)
        return Observation(status, reused, (), reason, is_pending, group_ended)

    def signal_verified_group(self, run, signum, *, members=(), timeout=None):
        from platform_compat import _win32_process
        facts, delivery = _win32_process.win32_signal_verified_job(run, signum, members=members, timeout=timeout)
        status, reused, group_ended, is_pending, reason = evaluate_windows_observation(facts)
        return Observation(status, reused, (), reason, is_pending, group_ended), delivery


def _list_processes(columns, timeout):
    """The output of ps with these columns, or None."""
    limit = SNAPSHOT_SECONDS if timeout is None else timeout
    if limit <= 0:
        return None
    try:
        listed = subprocess.run(["ps", "-A", "-o", columns], capture_output=True, text=True, errors="replace",
                                timeout=limit, stdin=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"})
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return listed.stdout if listed.returncode == 0 else None


def _libsystem():
    return ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)


def _boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


SYSTEM = WindowsSystem() if is_windows() else System()


def is_living(process):
    """A zombie has ended. Only its parent has not read the exit status yet."""
    return process is not None and not process.stat.startswith("Z")


def started_later(moment, started_at):
    """Whether `moment` is in a later second than the recorded time, which has no fraction."""
    try:
        recorded = datetime.strptime(started_at or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return moment is not None and moment >= recorded.timestamp() + 1


def _runner_state(run, processes, system):
    """gone, reused, living or unknown."""
    pid = run.get("pid") or 0
    if pid <= 0 or not is_living(processes.get(pid)):
        return "gone"
    # The runner never changes its user, and macOS does not tell the start identity of another user's process.
    if processes[pid].uid is not None and processes[pid].uid != system.own_uid():
        return "reused"
    identity = system.start_identity(pid)
    if identity is None:
        return "unknown"
    if run.get("runnerStart"):
        return "living" if identity == run["runnerStart"] else "reused"
    # The runner exists before it claims, so a process from a later second is another one.
    return "reused" if started_later(system.start_time(identity), run.get("startedAt")) else "unknown"


def _own_lineage(processes, system):
    """This process and its ancestors, or None if the snapshot does not have them."""
    lineage, pid = [], system.own_pid()
    while pid > 1 and pid not in lineage:
        if pid not in processes:
            # A parent in another PID namespace has the number 0 and ends the walk above.
            return None
        lineage.append(pid)
        pid = processes[pid].ppid
    return lineage


def _identity_in_group(pid, pgid, system):
    """The start identity of a process that is in this group now, else None. Both come from one record, because a process
    can leave its group and keep its start identity, and its ID can be used again."""
    found = system.start_and_group(pid)
    return found[0] if found and found[1] == pgid else None


def _is_held_by_runner(run, processes, system):
    """Whether the leader has ended and its living runner has not read the exit status yet.

    The ID of the group still belongs to this leader then, so every process in the group is one of this run."""
    leader = processes.get(run["pgid"])
    return (leader is not None and not is_living(leader) and bool(run.get("runnerStart"))
            and (leader.ppid, leader.pgid) == (run.get("pid"), run["pgid"])
            and _runner_state(run, processes, system) == "living")


def _group_state(run, processes, known, system):
    """(gone, reused, owned or unknown, the verified members, one sentence)."""
    pgid = run.get("pgid") or 0
    if pgid <= 0:
        return "gone", (), "no process group is recorded"
    group = {pid: process for pid, process in processes.items() if process.pgid == pgid and is_living(process)}
    if not group:
        return "reused" if is_living(processes.get(pgid)) else "gone", (), "the process group is empty"
    start = run.get("groupStart")
    is_held = _is_held_by_runner(run, processes, system)
    if not start and not is_held:
        return "unknown", (), "the process group has no recorded start identity"
    leader = pgid if pgid in group else None
    if leader:
        identity = system.start_identity(leader)
        if identity is None:
            return "unknown", (), "the start identity of the group leader cannot be read"
        if identity != start:
            return "reused", (), "another process has the ID of the group leader"
        witness, proven = leader, start
    else:
        # The ID of a group is not used again while a member remains, so one known member proves the whole group.
        if is_held:
            known = (*known, *((pid, _identity_in_group(pid, pgid, system)) for pid in sorted(group)
                               if group[pid].uid == system.own_uid()))
        witness, proven = next(((pid, identity) for pid, identity in known if identity and pid in group
                                and _identity_in_group(pid, pgid, system) == identity), (None, None))
        if witness is None:
            return "unknown", (), "the group leader has ended and no remaining process was verified before"
    lineage = _own_lineage(processes, system)
    if pgid <= 1 or group[witness].uid != system.own_uid():
        return "unknown", (), "the process group belongs to another user"
    session = system.session(witness)
    if (lineage is None or pgid == system.own_pgid() or set(lineage) & set(group)
            or session is None or session == system.session(system.own_pid())):
        return "unknown", (), "the process group is not separate from this process"
    others = [pid for pid in sorted(group) if pid != witness and group[pid].uid == system.own_uid()][:MEMBER_LIMIT - 1]
    identities = [(pid, _identity_in_group(pid, pgid, system)) for pid in others]
    # Read last, because a signal can follow directly after this proof.
    if _identity_in_group(witness, pgid, system) != proven:
        return "unknown", (), "the process that proved the group has changed during the proof"
    members = ((pid, identity) for pid, identity in identities if identity)
    return "owned", ((witness, proven), *members), "the process group is verified"


def _gone_since_boot(run, system):
    """The observation of a run from before the last start of the system, else None."""
    if started_later(system.boot_time(), run.get("startedAt")):
        return Observation(PROVEN_GONE, True, (), "the system was started again after this run", group_ended=True)
    return None


def _observe_without_list(run, system):
    """Only the absence of every recorded ID or a later boot is a proof here, and nothing proves ownership."""
    if system.is_absent(run.get("pid") or 0) and system.is_run_absent(run):
        return Observation(PROVEN_GONE, False, (), "no recorded process is alive", group_ended=True)
    return (_gone_since_boot(run, system)
            or Observation(UNKNOWN, False, (), "the process list could not be read completely"))


def observe(run, *, members=(), system=None, timeout=None):
    """Observe the processes of an activeRun record. `members` were verified earlier by the same cancellation."""
    system = system or SYSTEM
    custom = system.observe_run(run, members=members, timeout=timeout)
    if custom is not None:
        return custom
    processes = system.snapshot(timeout)
    # The list must at least have the process that asked for it.
    if not processes or system.own_pid() not in processes:
        return _observe_without_list(run, system)
    group, verified, reason = _group_state(run, processes, members, system)
    if group == "owned":
        return Observation(OWNED_LIVE, False, verified, reason)
    runner = _runner_state(run, processes, system)
    is_reused = "reused" in (group, runner)
    has_ended = group != "unknown"
    if has_ended and runner in ("gone", "reused"):
        return Observation(PROVEN_GONE, is_reused, (), "no recorded process is alive", group_ended=True)
    gone = _gone_since_boot(run, system)
    if gone:
        return gone
    has_leader = is_living(processes.get(run.get("pgid") or 0)) and group != "reused"
    is_pending = runner in ("living", "unknown") and not has_leader
    if has_ended:
        reason = "the runner is alive and its command is not"
    return Observation(UNKNOWN, is_reused, (), reason, is_pending, has_ended)


def child_group_identity(pgid, *, system=None):
    """Start identity of `pgid` when its leader is a living child of this process in its own session, else None."""
    system = system or SYSTEM
    if isinstance(system, WindowsSystem):
        from platform_compat import _win32_launch
        return _win32_launch.lookup_held_child_group_identity(pgid)
    own = system.own_pid()
    if pgid <= 1 or pgid in (own, system.own_pgid()) or system.session(pgid) != pgid:
        return None
    leader = (system.snapshot() or {}).get(pgid)
    if not is_living(leader) or leader.ppid != own or leader.pgid != pgid or system.session(own) == pgid:
        return None
    return system.start_identity(pgid)


def signal_group(run, signum, *, members=(), system=None, timeout=None, on_delivery=None):
    """Prove ownership again and send `signum` to the group. Returns the observation, signals only OWNED_LIVE."""
    system = system or SYSTEM
    observation, delivery = system.signal_verified_group(run, signum, members=members, timeout=timeout)
    if on_delivery is not None:
        on_delivery(delivery)
    return observation
