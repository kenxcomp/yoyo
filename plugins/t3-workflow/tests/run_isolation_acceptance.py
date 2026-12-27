#!/usr/bin/env python3
"""Run every plugin suite under a sentinel HOME with collection on. Its observation store must stay empty.

This is a separate acceptance step and not part of test discovery. Each suite runs with its normal command and
gets no private HOME from here, because that would hide a missing isolation.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

REPO = Path(__file__).resolve().parents[3]
PLUGINS = REPO / "plugins"
STORE = ".t3-workflow-observations"
# The directories of the `unittest discover` commands in CLAUDE.md.
DISCOVERED = {"t3-workflow/" + name for name in
              ("tests", "observability", "model-settings", "recommendations", "retry", "benchmarks")}
# Runtime modules. Only their names look like tests.
NOT_TESTS = {"t3-workflow/policy/test_gate.py", "t3-workflow/policy/test_scope.py"}
SCRIPTS = {".py": [sys.executable, "-B"], ".sh": ["bash"], ".pl": ["perl"], ".mjs": ["node", "--test"]}
# Seconds. In the probe on a heavily loaded machine these suites took 370 to 1340 seconds, all others up to 260.
LIMIT, SLOW_LIMIT, TOTAL_LIMIT = 900, 2700, 14400
SLOW = {"test-t3-cr-state.sh", "test_cross_repo_groups.py", "test_peer_inquiry_release.py", "test_peer_inquiry_unit.py",
        "test_retirement_blockers.py", "test_retirement_phases.py", "test_retirement_unit.py", "test_settlement_unit.py"}
PREFERENCES = dict(v=1, metrics=True, global_layer={}, project={}, thread={}, task={})


def looks_like_test(path):
    stem = path.stem.lower()
    return (path.suffix in {*SCRIPTS, ".js", ".cjs", ".ts", ".rb", ".bash", ".zsh"}
            and (stem.startswith(("test_", "test-")) or stem.endswith(("_test", "-test", ".test", ".spec"))))


def inventory(root=PLUGINS):
    """Return {relative path: command} and the entry points that no command covers."""
    commands, uncovered = {}, []
    for path in sorted(p for p in root.rglob("*") if p.is_file() and looks_like_test(p)):
        name = path.relative_to(root).as_posix()
        if name in NOT_TESTS:
            continue
        if path.suffix == ".py" and path.name.startswith("test_"):
            if path.parent.relative_to(root).as_posix() not in DISCOVERED:
                uncovered.append(name)
                continue
            commands[name] = [sys.executable, "-B", "-m", "unittest", "discover", "-s", str(path.parent), "-p", path.name]
        elif path.suffix in SCRIPTS:
            commands[name] = [*SCRIPTS[path.suffix], str(path)]
        else:
            uncovered.append(name)
    return commands, uncovered


def environment(home, metrics):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("T3_", "GIT_", "XDG_", "CR_LOOP_"))}
    env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
    if metrics != "unset":
        env["T3_WORKFLOW_METRICS"] = metrics
    return env


def store_entries(home):
    """The store directory itself counts, because only a writer creates it."""
    store = home / STORE
    return 1 + sum(1 for _ in store.rglob("*")) if os.path.lexists(store) else 0


def wait(process, deadline, stop):
    """Return the exit code, or None after the time limit. The complete process group ends either way."""
    try:
        while not stop.is_set() and time.monotonic() < deadline:
            try:
                return process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        return None
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        process.wait()


def run(name, command, metrics, limit, deadline, stop):
    started = time.monotonic()
    result = dict(suite=name, metrics=metrics, seconds=0, problems=[], output="")
    if stop.is_set() or started >= deadline:
        result["problems"].append("not started before the total time limit")
        return result
    home = Path(tempfile.mkdtemp(prefix="t3-sentinel-")).resolve()
    try:
        preferences = home / ".config/t3-workflow/strategy.json"
        preferences.parent.mkdir(mode=0o700, parents=True)
        preferences.write_text(json.dumps(PREFERENCES), encoding="utf-8")
        with tempfile.TemporaryFile() as log:
            try:
                process = subprocess.Popen(command, cwd=REPO, env=environment(home, metrics), stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                code = wait(process, min(started + limit, deadline), stop)
                if code is None:
                    result["problems"].append("stopped at the time limit")
                elif code:
                    result["problems"].append(f"exit code {code}")
            except OSError as exc:
                result["problems"].append("cannot start: " + type(exc).__name__)
            # A failed suite can also have written, so the store is inspected in every case.
            entries = store_entries(home)
            if entries:
                result["problems"].append(f"{entries} entries in the observation store")
            if result["problems"]:
                log.seek(max(0, log.seek(0, os.SEEK_END) - 4000))
                result["output"] = log.read().decode(errors="replace")
    finally:
        # A process that a stopped suite left behind can still write here.
        shutil.rmtree(home, ignore_errors=True)
    result["seconds"] = round(time.monotonic() - started, 1)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("suites", nargs="*", help="run only paths that contain one of these texts (default: all)")
    cli.add_argument("--metrics", choices=("unset", "1"), action="append", help="override to test (default: both)")
    cli.add_argument("--jobs", type=int, default=2, help="suites at the same time (default 2)")
    cli.add_argument("--suite-timeout", type=int, help=f"seconds per suite (default {LIMIT}, {SLOW_LIMIT} for slow ones)")
    cli.add_argument("--total-timeout", type=int, default=TOTAL_LIMIT, help=f"seconds in total (default {TOTAL_LIMIT})")
    cli.add_argument("--list", action="store_true", help="print the inventory and exit")
    args = cli.parse_args()
    if args.jobs < 1 or args.total_timeout < 1 or (args.suite_timeout is not None and args.suite_timeout < 1):
        cli.error("limits must be positive")
    commands, uncovered = inventory()
    for name in uncovered:
        print("UNCOVERED", name)
    selected = {name: command for name, command in commands.items()
                if not args.suites or any(text in name for text in args.suites)}
    if not selected:
        cli.error("no suite matches")
    if args.list:
        print("\n".join(selected))
        return int(bool(uncovered))
    stop = threading.Event()
    # Suites run in their own process groups, so a terminated runner has to end them itself.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    started = time.monotonic()
    deadline = started + args.total_timeout
    results = []
    with ThreadPoolExecutor(args.jobs) as pool:
        # The slow suites start first, so that a single one does not extend the end of the run.
        jobs = [pool.submit(run, name, command, metrics,
                            args.suite_timeout or (SLOW_LIMIT if Path(name).name in SLOW else LIMIT), deadline, stop)
                for name, command in sorted(selected.items(), key=lambda item: Path(item[0]).name not in SLOW)
                for metrics in args.metrics or ("unset", "1")]
        try:
            for job in as_completed(jobs):
                result = job.result()
                results.append(result)
                print("{} {:>7}s metrics={:<5} {}".format("FAIL" if result["problems"] else "ok  ", result["seconds"],
                                                          result["metrics"], result["suite"]), flush=True)
                if result["problems"]:
                    print("     " + "; ".join(result["problems"]) + "\n" + result["output"], flush=True)
        except BaseException:
            stop.set()
            pool.shutdown(cancel_futures=True)
            raise
    failed = [r for r in results if r["problems"]]
    slowest = max(results, key=lambda r: r["seconds"])
    print(f"{len(results)} runs, {len(failed)} failed, {len(uncovered)} uncovered entry points, "
          f"{round(time.monotonic() - started, 1)}s in total, slowest {slowest['suite']} {slowest['seconds']}s")
    return int(bool(failed or uncovered))


if __name__ == "__main__":
    sys.exit(main())
