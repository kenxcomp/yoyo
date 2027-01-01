"""The three Git commands that delete something, each behind a gate that opens only for a registered process."""
import os
import signal
import subprocess

from . import journal
from .facts import HEADS

LOCAL_SECONDS, PUSH_SECONDS = 600, 120
# The shell waits for one word and then becomes Git, so the journal knows the process before Git can change anything. If this
# program ends first, the shell reads the end of the pipe and Git never starts.
_GATE = 'read -r word && [ "$word" = go ] && exec "$@"'


def remove_worktree(main, path):
    return ["git", "-C", main, "worktree", "remove", "--", path]


def delete_branch(main, branch, expected):
    return ["git", "-C", main, "update-ref", "--no-deref", "-d", HEADS + branch, expected]


def _end(proc):
    try:
        # Git starts further processes, such as a transport or a hook.
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run(argv, *, register, environment=None, seconds=LOCAL_SECONDS):
    """The exit code of one command, or None without one. `register` stores the identity of its process first.

    Nothing of its output is kept, because an error text can hold the URL of origin."""
    proc = subprocess.Popen(["/bin/sh", "-c", _GATE, "sh", *argv], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=environment, start_new_session=True)
    try:
        register(journal.identity_of(proc.pid))
        proc.stdin.write(b"go\n")
        proc.stdin.close()
        return proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return None
    finally:
        if proc.poll() is None:
            _end(proc)
            proc.wait()
        if not proc.stdin.closed:
            proc.stdin.close()
