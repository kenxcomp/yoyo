#!/usr/bin/env python3
"""Hard-enforced tiered test gate CLI: PreToolUse hook, managed runner, state-machine locks and hook installer."""
import argparse
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from communication.contracts import encode
from observability.quality import record_quality
from policy import BUILD, VERIFICATION, invocation_error, test_gate

BLOCK_EXIT_CODE = 42
RUN_ERRORS = (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired)


def _stage_num(stage_name):
    if stage_name.startswith("stage1"):
        return 1
    if stage_name.startswith("stage2"):
        return 2
    if stage_name.startswith("stage3") or stage_name == "completed":
        return 3
    return 0


def _emit_quality(ctx, *, event_id, outcome, scope=None, duration_ms=None, failure_cause=None):
    """Best-effort, fail-open quality observation. Never affects gate decisions."""
    try:
        if not ctx:
            return
        meta = ctx["state"].get("taskMeta") or {}
        route = (meta.get("modelConfig") or {}).get("_routing") or {}
        project = route.get("project") or ctx.get("projectId")
        coordinator = route.get("thread") or meta.get("coordinatorThreadId")
        task = route.get("task") or meta.get("taskThreadId") or ctx["state"].get("taskBranch")
        if not (project and coordinator and task):
            return
        event = {
            "v": 1,
            "event_id": event_id,
            "kind": "test",
            "stage": _stage_num(ctx["state"].get("stage", "")),
            "outcome": outcome,
        }
        if scope in ("focused", "task-full", "repo-wide"):
            event["scope"] = scope
        if isinstance(duration_ms, int) and duration_ms >= 0:
            event["duration_ms"] = min(duration_ms, 86_400_000)
        if failure_cause in test_gate.FAILURE_CAUSES:
            event["failure_cause"] = failure_cause
        record_quality(project=project, coordinator=coordinator, task=task, event=event)
    except Exception:
        pass


def _metrics_context(result):
    """The context for a quality event. A build is no test run, so it has none."""
    return None if result.get("evidenceKind") == BUILD else result.get("context")


def _safe_event_id(prefix, *parts):
    h = hashlib.sha256(":".join(str(p) for p in parts).encode("utf-8", errors="replace")).hexdigest()[:24]
    return f"tg:{prefix}:{h}"


def _command_from_args(args):
    if getattr(args, "command", None):
        return args.command, None
    rest = list(getattr(args, "cmd", []) or [])
    if rest and rest[0] == "--":
        rest = rest[1:]
    if not rest:
        raise ValueError("provide --command <str> or -- <cmd...>")
    return " ".join(shlex.quote(x) for x in rest), rest


def _record_builds(result, argv=None, cwd=None):
    """Register the output folders of an allowed command. Returns a warning or None and never fails."""
    if not result.get("buildSegments"):
        return None
    try:
        from buildoutputs import observe
        return observe.record(result["buildSegments"] if argv is None else test_gate.build_segments(argv, cwd))
    except Exception:
        return None


def _visual_push(trace, cwd):
    """The message that stops a push of a gated task, or None. A command without a marker opens and starts nothing here."""
    gated = trace.gated(cwd)
    if not gated:
        return None
    try:
        from policy import push_guard
        refusal = push_guard.refusal(gated, cwd)
    except Exception as exc:
        refusal = "push_visual_gate", f"visual gate invalid: evaluator_error; next: repair this error, then push again: {exc}"
    return refusal and f"[T3_VISUAL_GATE_BLOCKED] code={refusal[0]}\n{refusal[1]}"


def cmd_hook(args):
    raw = sys.stdin.read()
    try:
        parsed = test_gate.parse_hook_stdin(raw, harness=args.harness)
    except Exception:
        rc, out, err = test_gate.format_hook_response(args.harness if args.harness != "auto" else "claude", True)
        if out:
            print(out)
        if err:
            sys.stderr.write(err)
        return rc

    harness = parsed["harness"]
    command = parsed["command"]
    cwd = parsed["cwd"]
    if not command:
        rc, out, err = test_gate.format_hook_response(harness, True)
        if out:
            print(out)
        return rc

    trace = test_gate.PushTrace(Path(cwd).resolve()) if "push" in command else None
    result = test_gate.evaluate_command(command, cwd, trace)
    # Require raw task-full/repo-wide commands even in final-gate to execute via `t3-test-gate.py run`
    # so lease consumption, drift verification, same-SHA dedup, and mandatory failure diagnosis are enforced!
    if result["allowed"] and result.get("code") == "ALLOWED_FINAL_GATE":
        script_abs = str(Path(__file__).resolve())
        result = dict(
            result,
            allowed=False,
            code="FINAL_GATE_REQUIRES_MANAGED_RUN",
            reason=(
                f"Final-gate {result['tier']} {'heavy build' if result.get('heavyReason') else 'test run'} MUST execute "
                "through managed wrapper "
                "so clean-tree binding, lease consumption, same-SHA dedup, and failure diagnosis are enforced."
            ),
            hint=f'python3 -B "{script_abs}" run -- {command}',
        )

    if result["allowed"]:
        blocked = trace and _visual_push(trace, cwd)
        # A command that the visual gate stops builds nothing.
        notice = None if blocked else _record_builds(result)
        rc, out, err = test_gate.format_hook_response(harness, not blocked, blocked or "", notice=notice)
        if out:
            print(out)
        if err:
            sys.stderr.write(err)
        return rc

    ctx = result.get("context")
    if ctx:
        test_gate.record_blocked_best_effort(ctx)
        _emit_quality(
            _metrics_context(result),
            event_id=_safe_event_id("blk", result.get("head", ""), result["code"], time.time_ns()),
            outcome="blocked",
            scope=result["tier"] if result["tier"] in ("focused", "task-full", "repo-wide") else None,
        )

    msg = test_gate.format_block_message(result)
    rc, out, err = test_gate.format_hook_response(harness, False, msg)
    if out:
        print(out)
    if err:
        sys.stderr.write(err)
    return rc


def cmd_check(args):
    cmd_str, _ = _command_from_args(args)
    result = test_gate.evaluate_command(cmd_str, args.cwd)
    public = {"heavyReason": None, "evidenceKind": VERIFICATION,
              **{k: v for k, v in result.items() if k not in ("context", "buildSegments")}}
    if not result["allowed"]:
        ctx = result.get("context")
        if ctx and not args.dry_run:
            test_gate.record_blocked_best_effort(ctx)
            _emit_quality(
                _metrics_context(result),
                event_id=_safe_event_id("chk", result.get("head", ""), result["code"], time.time_ns()),
                outcome="blocked",
                scope=result["tier"] if result["tier"] in ("focused", "task-full", "repo-wide") else None,
            )
        if args.json:
            print(encode(public))
        else:
            sys.stderr.write(test_gate.format_block_message(result) + "\n")
        return BLOCK_EXIT_CODE
    if args.json:
        print(encode(public))
    return 0


def _is_attached(cwd, run_id, pgid, system, checkpoint):
    """Record the group of the waiting launcher. The command starts only with True."""
    checkpoint("launcher-started")
    is_attached = test_gate.update_active_run_pgid(cwd, run_id=run_id, pgid=pgid, system=system,
                                                   before_save=lambda: checkpoint("attach-try"))
    if is_attached:
        checkpoint("attached")
    return is_attached


class Output:
    """Both streams of one `run` invocation. Nothing else of it may write to them, because only these writers can never
    block the exit."""

    def __init__(self):
        from policy import run_watch
        self._drain = run_watch.drain
        self.out, self.err = run_watch.BoundedFdWriter(sys.stdout), run_watch.BoundedFdWriter(sys.stderr)
        self._has_told_loss = False

    def limit_wait(self, quiet):
        self.out.limit_wait(quiet)
        self.err.limit_wait(quiet)

    def notice(self, text):
        self.err.write(text, is_notice=True)

    def report(self, text):
        """A notice behind everything that the command has printed."""
        self.settle()
        self.notice(text)

    def settle(self):
        """Let the output of the command leave first. Returns the lost bytes per stream, empty without a loss."""
        self._drain((self.out, self.err), cap=5.0, stall=0.5)
        return {name: writer.dropped for name, writer in (("stdout", self.out), ("stderr", self.err)) if writer.dropped}

    def told_loss(self):
        self._has_told_loss = True

    def flush(self):
        """Notices leave before a command that inherits the streams."""
        self._drain((self.err, self.out), cap=1.0, stall=1.0, with_notices=True)

    def close(self):
        dropped = self.settle()
        if dropped and not self._has_told_loss:
            self.notice(f"[T3_TEST_GATE_OUTPUT_DROPPED] {encode({'droppedBytes': dropped})} The reader of this output "
                        "was too slow. The result of the command is not affected.\n")
        self.flush()


def _end_of_cancelled_run(output, cwd, run_id, exit_code, system):
    """Help to close a run with an intent, and tell the caller that its command gave no result."""
    from policy import stale_run
    # The canceller knows whether its second signal was needed, so it gets a moment to write the record itself.
    outcome = stale_run.KILLED if exit_code == -signal.SIGKILL else stale_run.TERMINATED
    is_closed = stale_run.close_run(cwd, run_id, system=system, outcome=outcome, grace=2.0)
    output.report(
        f"\n[T3_TEST_GATE_CANCELLED] Run {run_id} was cancelled. Its result is not recorded and needs no diagnosis.\n"
    )
    if not is_closed:
        output.notice("Processes of the run are left, so its record stays. End it with: "
                      f"python3 -B \"{Path(__file__).resolve()}\" abort-run --kill\n")
    return BLOCK_EXIT_CODE


def _report_timeout(output, end, settled, tails, *, pgid, run_id=None, cwd=None):
    """The structured line about a timeout, with the way to recover what could not be finished. Returns this way."""
    from policy import run_watch
    recovery = None
    if run_id and (not end.group_ended or settled.get("persistenceError")):
        # With a stored marker and an ended group, nothing is left to signal.
        kill = "" if end.group_ended and end.has_marker else " --kill"
        place = "" if Path(cwd).resolve() == Path.cwd() else f" --cwd {shlex.quote(str(cwd))}"
        recovery = f"python3 -B \"{Path(__file__).resolve()}\" abort-run --run-id {run_id}{kill}{place}"
    elif not end.group_ended:
        recovery = (f"Processes are left in group {pgid}. Inspect them with: "
                    f"ps -A -o pid,ppid,pgid,command | awk '$3=={pgid}'")
    dropped = output.settle()
    output.told_loss()
    output.notice("\n" + run_watch.report_line(
        end.termination, end.watch, outcome=end.outcome, signals=end.signals, processes=end.processes,
        tails=[run_watch.safe_tail(*tail) for tail in tails], confirmation=settled["stateConfirmation"],
        error=settled.get("persistenceError"), dropped=dropped, recovery=recovery))
    if recovery:
        output.notice(f"Recovery: {recovery}\n")
    return recovery


def _run_failure(exc):
    return str(exc) if type(exc) is ValueError else type(exc).__name__


def cmd_run(args, *, system=None, checkpoint=None):
    output = Output()
    try:
        return _run(args, output, system, checkpoint or (lambda name: None))
    except RUN_ERRORS as exc:
        output.report(f"t3-test-gate: {_run_failure(exc)}\n")
        return 1
    finally:
        output.close()


def _end_of_timed_out_run(output, end, settled, tails, *, metrics, tier, run_id, head, cwd, pgid):
    """Report the timeout of a managed run, and for a final check also the diagnosis that it needs."""
    from policy import run_watch
    is_planning, elapsed = end.termination["planningBaseline"], end.termination["elapsedMs"]
    scope = tier if tier in ("task-full", "repo-wide") or is_planning else "task-full"
    if scope in ("focused", "task-full", "repo-wide"):
        _emit_quality(metrics, event_id=_safe_event_id("baseline" if is_planning else "fail", head, scope, run_id),
                      outcome="failed", scope=scope, duration_ms=elapsed)
    recovery = _report_timeout(output, end, settled, tails, pgid=pgid, run_id=run_id, cwd=cwd)
    what = f"on HEAD {head[:12]} ({end.termination['status']}, exit={run_watch.EXIT_CODE}, duration={elapsed}ms)"
    if is_planning:
        output.notice(f"\n[T3_TEST_GATE_PLANNING_BASELINE] A timeout ended this baseline {what}. Diagnostic only, no "
                      "final verification recorded.\n")
        return run_watch.EXIT_CODE
    output.notice(f"\n[T3_TEST_GATE_FINAL_FAILURE] A timeout ended this {scope} run {what}.\n"
                  + run_watch.guidance(end.termination, end.watch))
    if settled["stateConfirmation"] != "confirmed":
        # Neither the revoked lease nor the diagnosis is known to be stored.
        output.notice("The workflow state does not confirm the end of this run. "
                      + ("Run the recovery command above first. Then look" if recovery else "Look")
                      + " for a pending diagnosis in:\n"
                      f"  python3 -B \"{Path(__file__).resolve()}\" status --cwd {shlex.quote(str(cwd))}\n")
    elif end.group_ended:
        output.notice("The final-gate lease of this run is revoked and a diagnosis is REQUIRED before the next "
                      "unlock:\n"
                      f"  python3 -B \"{Path(__file__).resolve()}\" record-failure-cause --category <category> "
                      "--summary \"<what stopped the command>\" --prevention \"<how to prevent>\"\n")
    return run_watch.EXIT_CODE


def _run(args, output, system, checkpoint):
    from policy import run_watch
    cmd_str, argv = _command_from_args(args)
    result = test_gate.evaluate_command(cmd_str, args.cwd)
    if not result["allowed"]:
        ctx = result.get("context")
        if ctx:
            test_gate.record_blocked_best_effort(ctx)
            _emit_quality(
                _metrics_context(result),
                event_id=_safe_event_id("runblk", result.get("head", ""), result["code"], time.time_ns()),
                outcome="blocked",
                scope=result["tier"] if result["tier"] in ("focused", "task-full", "repo-wide") else None,
            )
        output.notice(test_gate.format_block_message(result) + "\n")
        return BLOCK_EXIT_CODE

    limits = test_gate.resolve_run_limits(args.cwd, result.get("context"), quiet=args.quiet_timeout,
                                          wall=args.wall_timeout)
    output.limit_wait(limits.quiet)
    watch = run_watch.RunWatch(limits)
    tier = result.get("tier")
    ctx = result.get("context")
    gov_wts = result.get("governedWorktrees") or []
    in_final_gate = bool(
        result.get("governed")
        and ctx
        and ctx["role"] == "host"
        and test_gate._lease_valid(ctx["state"]["testGate"], ctx["info"]["head"])[0]
    )
    if args.final_check and in_final_gate and result["stage"] == "stage1-planning":
        output.notice("[T3_TEST_GATE_BLOCKED] Planning baselines cannot use --final-check.\n")
        return BLOCK_EXIT_CODE
    if args.final_check and result.get("governed") and not in_final_gate:
        output.notice(
            "[T3_TEST_GATE_BLOCKED] code=FINAL_CHECK_REQUIRES_ACTIVE_LEASE "
            "Reason: --final-check requires an active host final-gate lease on current HEAD; will not fall back to unmanaged execution.\n"
        )
        return BLOCK_EXIT_CODE

    # Every command executed via `t3-test-gate.py run` during an active final-gate lease
    # (including task-full, repo-wide, focused, build, lint) is managed with shell=False for exact exit status & drift checks!
    managed_final = in_final_gate
    target_wt = str(ctx["info"]["worktreeRoot"]) if (result.get("governed") and ctx) else args.cwd
    suite_key = result.get("suiteKey") or test_gate.command_hash(cmd_str)
    final_spec = None
    metrics, evidence = ctx, {}

    if managed_final:
        if len(gov_wts) > 1:
            output.notice(
                "[T3_TEST_GATE_BLOCKED] code=MULTI_WORKTREE_FINAL_RUN_FORBIDDEN "
                "Reason: A final-gate run must target a single governed worktree per invocation.\n"
            )
            return BLOCK_EXIT_CODE
        try:
            final_spec = test_gate.parse_final_gate_invocation(cmd_str, argv, args.cwd)
        except ValueError as exc:
            output.notice(f"[T3_TEST_GATE_BLOCKED] {exc}\n")
            return BLOCK_EXIT_CODE
        suite_key = test_gate.suite_identity_hash(
            final_spec["cwd"], target_wt, final_spec["argv"], env_overrides=final_spec["env_overrides"]
        )
        # The evidence belongs to the executed command, also when a leading `cd` was the segment that was reported.
        decision = test_gate.decide_segment(final_spec["segment"], final_spec["argv"], ctx["policy"])
        evidence = {"evidence_kind": decision.evidence_kind, "heavy_reason": decision.heavy_reason}
        if decision.evidence_kind == BUILD:
            metrics = None

    run_id = None
    if managed_final:
        try:
            claim = test_gate.claim_active_run(
                target_wt,
                command=cmd_str,
                tier=tier,
                suite_key=suite_key,
                pid=os.getpid(),
                expected_stage=result["stage"],
                evidence_kind=evidence["evidence_kind"],
                system=system,
                checkpoint=checkpoint,
                watch=watch.snapshot(),
            )
            run_id = claim["runId"]
        except ValueError as exc:
            output.notice(f"[T3_TEST_GATE_BLOCKED] {exc}\n")
            return BLOCK_EXIT_CODE
        checkpoint("claimed")
        if not limits.quiet and not limits.wall:
            output.notice("[T3_TEST_GATE_WARNING] Both timeouts are disabled, so a command that hangs keeps this run "
                          "and its build lock until somebody ends it.\n")

    notice = _record_builds(result, *((final_spec["exec_argv"], final_spec["exec_cwd"]) if managed_final else ()))
    if notice:
        output.notice(notice + "\n")

    started = time.monotonic()
    exec_rc = 127
    end = group = publisher = None
    run_res = {}
    duration_ms = 0

    def attach(pgid):
        nonlocal group
        group = pgid
        return not managed_final or _is_attached(target_wt, run_id, pgid, system, checkpoint)

    def running():
        nonlocal publisher
        if managed_final:
            publisher = test_gate.watch_publisher(target_wt, run_id, group, watch, output.notice, system=system)
            publisher.start()
        checkpoint("command-started")

    def time_out(launch):
        if publisher:
            publisher.stop()
        return test_gate.end_timed_out_run(
            launch, watch, cwd=target_wt, run_id=run_id, evidence_kind=evidence.get("evidence_kind"),
            is_planning=managed_final and result["stage"] == "stage1-planning", system=system, checkpoint=checkpoint,
        )

    try:
        bash_bin = None if argv is not None else shutil.which("bash")
        exec_argv = argv if argv is not None else [bash_bin or "/bin/sh", "-c", cmd_str]
        if managed_final or limits.quiet or limits.wall:
            run_env = dict(os.environ)
            if managed_final:
                exec_argv = final_spec["exec_argv"]
                run_env.update(final_spec["exec_env"])
            run_res = invocation_error.run_managed_with_tee(
                exec_argv,
                cwd=final_spec["exec_cwd"] if managed_final else args.cwd,
                env=run_env,
                start_new_session=True,
                runner=invocation_error.detect_runner(exec_argv=exec_argv) if managed_final else "wrapper",
                on_started=attach,
                on_running=running,
                watch=watch,
                on_timeout=time_out,
                streams=(output.out, output.err),
                stops_unread=not managed_final,  # The output of a managed run is evidence, also without a reader.
            )
            if publisher:
                publisher.stop()
            if run_res.get("notStarted"):
                test_gate.release_unstarted_run(target_wt, run_id=run_id)
                output.notice(
                    f"[T3_TEST_GATE_NOT_STARTED] Run {run_id} could not be recorded, so nothing of the command ran. "
                    "The lease and its count are unchanged. Please retry the same command.\n"
                )
                return BLOCK_EXIT_CODE
            checkpoint("command-ended")
            exec_rc, duration_ms, end = run_res["exitCode"], run_res["durationMs"], run_res.get("timeout")
            if not managed_final and run_res["spawnFailureKind"]:
                exec_rc = 127
        else:
            output.flush()
            # Without any limit, the command keeps the terminal of the caller.
            exec_rc = subprocess.run(exec_argv, cwd=args.cwd, shell=False).returncode
            duration_ms = max(0, int((time.monotonic() - started) * 1000))
    except OSError as exc:
        output.notice(f"t3-test-gate: failed to execute command: {exc}\n")
        exec_rc = 127
        duration_ms = max(0, int((time.monotonic() - started) * 1000))

    if end is not None and not managed_final:
        _report_timeout(output, end, {"stateConfirmation": "not-applicable"}, run_res["tails"], pgid=group)
    if managed_final and run_id is not None:
        try:
            settled = test_gate.settle_timed_out_run(
                target_wt, run_id, end, run_res["outputEvidenceDigest"], system=system, checkpoint=checkpoint,
            ) if end is not None else test_gate.settle_active_run(
                target_wt,
                run_id=run_id,
                command=cmd_str,
                tier=tier,
                suite_key=suite_key,
                exit_code=exec_rc,
                duration_ms=duration_ms,
                final_check=bool(args.final_check),
                spawn_failure_kind=run_res.get("spawnFailureKind"),
                pre_exec_usage_rejected=run_res.get("preExecUsageRejected"),
                output_evidence_digest=run_res.get("outputEvidenceDigest"),
                before_save=lambda: checkpoint("settle-try"),
                **evidence,
            )
        except test_gate.RunGoneError:
            output.report(f"\n[T3_TEST_GATE_RUN_CLEARED] The record of run {run_id} was cleared while its command ran "
                          f"(exit={exec_rc}). Nothing was recorded. Run the command again if you need its result.\n")
            return BLOCK_EXIT_CODE
        if settled.get("cancelled"):
            exit_code = _end_of_cancelled_run(output, target_wt, run_id, exec_rc, system)
            checkpoint("settled")
            return exit_code
        checkpoint("settled")
        if end is not None:
            return _end_of_timed_out_run(output, end, settled, run_res["tails"], metrics=metrics, tier=tier,
                                         run_id=run_id, head=result["head"], cwd=target_wt, pgid=group)
        if settled.get("planningBaseline"):
            if tier in ("focused", "task-full", "repo-wide"):
                _emit_quality(metrics, event_id=_safe_event_id("baseline", result["head"], tier, run_id),
                              outcome="failed" if exec_rc else "ran", scope=tier, duration_ms=duration_ms)
            output.report(
                f"\n[T3_TEST_GATE_PLANNING_BASELINE] HEAD {result['head'][:12]} "
                f"(exit={exec_rc}, duration={duration_ms}ms). Diagnostic only, no final verification recorded.\n"
            )
            if settled["drifted"]:
                output.report("[T3_TEST_GATE_DRIFT] HEAD or working tree changed. Discard this baseline.\n")
            if exec_rc:
                output.report("Record baseline failures and owners in the task plan before implementation.\n")
            return exec_rc or (BLOCK_EXIT_CODE if settled["drifted"] else 0)
        if exec_rc != 0:
            obs_tier = tier if tier in ("task-full", "repo-wide") else "task-full"
            _emit_quality(
                metrics,
                event_id=_safe_event_id("fail", result["head"], obs_tier, run_id),
                outcome="failed",
                scope=obs_tier,
                duration_ms=duration_ms,
            )
            output.report(
                f"\n[T3_TEST_GATE_FINAL_FAILURE] Unexpected {obs_tier} failure on HEAD {result['head'][:12]} "
                f"(exit={exec_rc}, duration={duration_ms}ms).\n"
                "Because prior focused tests passed, final-gate lease has been revoked and root-cause diagnosis is REQUIRED.\n"
                "Record cause before re-unlocking or delivering:\n"
                f"  python3 -B \"{Path(__file__).resolve()}\" record-failure-cause "
                "--category focused-scope-gap|cross-module-regression|red-spec-mismatch|flaky-or-env|stale-fixture-or-state|invocation-error "
                "--summary \"<why focused tests missed this>\" --prevention \"<how to prevent>\"\n"
            )
            return exec_rc
        if settled.get("drifted"):
            output.report(f"\n[T3_TEST_GATE_DRIFT] {settled['reason']}\n")
            return BLOCK_EXIT_CODE
        if tier in ("task-full", "repo-wide"):
            _emit_quality(
                metrics,
                event_id=_safe_event_id("pass", result["head"], tier, suite_key),
                outcome="ran",
                scope=tier,
                duration_ms=duration_ms,
            )
    elif result.get("governed") and ctx and tier == "focused":
        _emit_quality(
            ctx,
            event_id=_safe_event_id("foc", result["head"], suite_key, time.time_ns()),
            outcome="ran" if exec_rc == 0 else "failed",
            scope="focused",
            duration_ms=duration_ms,
        )
    return exec_rc


def cmd_status(args):
    ctx = test_gate.discover_context(args.cwd)
    if ctx is None:
        print(encode({"governed": False}))
        return 0
    tg = ctx["state"]["testGate"]
    head = ctx["info"]["head"]
    lease_ok, lease = test_gate._lease_valid(tg, head)
    out = {
        "governed": True,
        "role": ctx["role"],
        "stage": ctx["state"]["stage"],
        "head": head,
        "revision": tg.get("revision", 0),
        "effectiveScope": "focused-only" if ctx["role"] == "child-delegate" else ("final-gate" if lease_ok else "focused-only"),
        "storedScope": tg["scope"],
        "leaseActive": lease_ok and ctx["role"] == "host",
        "lease": lease if lease_ok else None,
        "activeRun": tg.get("activeRun"),
        "verifiedFullRuns": tg["verifiedFullRuns"],
        "buildRuns": tg.get("buildRuns") or [],
        "cancelledRuns": tg.get("cancelledRuns") or [],
        "timedOutRuns": tg.get("timedOutRuns") or [],
        "pause": tg.get("pause"),
        "pendingFailureDiagnosis": tg["pendingFailureDiagnosis"],
        "failureHistoryCount": len(tg["failureHistory"]),
        "blockedCount": tg["blockedCount"],
        "overrideCount": len(tg["overrides"]),
        "policy": ctx["policy"],
        "policySources": ctx["policySources"],
    }
    print(encode(out))
    return 0


def cmd_unlock_final(args):
    res = test_gate.unlock_final(
        args.cwd,
        purpose=args.purpose,
        reason=args.reason,
        allow_repo_wide=args.allow_repo_wide,
        max_runs=args.max_runs,
        ttl_seconds=args.ttl,
        cr_base=args.base,
        target_command=args.target_command,
    )
    print(encode(res))
    return 0


def cmd_grant_override(args):
    ctx = test_gate.discover_context(args.cwd)
    res = test_gate.grant_override(
        args.cwd,
        reason=args.reason,
        allow_repo_wide=args.allow_repo_wide,
        allow_planning_baseline=args.allow_planning_baseline,
        runs=args.runs,
        ttl_seconds=args.ttl,
    )
    if ctx:
        _emit_quality(
            ctx,
            event_id=_safe_event_id("ovr", res["head"], time.time_ns()),
            outcome="override",
            scope="repo-wide" if args.allow_repo_wide else "task-full",
        )
    print(encode(res))
    return 0


def cmd_abort_run(args):
    res = test_gate.abort_active_run(args.cwd, run_id=args.run_id, kill_alive=args.kill)
    print(encode(res))
    return 0


def cmd_record_full_failure(args):
    from policy import build_evidence
    ctx = test_gate.discover_context(args.cwd)
    res = test_gate.record_full_failure(
        args.cwd,
        command=args.command,
        tier=args.tier,
        exit_code=args.exit_code,
        duration_ms=args.duration_ms,
    )
    if ctx and build_evidence.failure_kind(res["pendingFailureDiagnosis"]) != BUILD:
        _emit_quality(
            ctx,
            event_id=_safe_event_id("fail", res["pendingFailureDiagnosis"]["headSha"], args.tier, time.time_ns()),
            outcome="failed",
            scope=args.tier,
            duration_ms=args.duration_ms,
        )
    print(encode(res))
    return 0


def cmd_record_failure_cause(args):
    from policy import build_evidence
    ctx = test_gate.discover_context(args.cwd)
    res = test_gate.record_failure_cause(
        args.cwd,
        category=args.category,
        summary=args.summary,
        prevention_hint=args.prevention,
        corrected_command=args.corrected_command,
        reclassify_legacy=bool(args.reclassify_legacy),
        evidence_file=args.evidence_file,
        original_command=args.original_command,
    )
    if ctx and build_evidence.failure_kind(res["record"]) != BUILD:
        _emit_quality(
            ctx,
            event_id=_safe_event_id("diag", res["record"]["headSha"], args.category, time.time_ns()),
            outcome="diagnosed",
            scope=res["record"]["tier"],
            failure_cause=args.category,
        )
    print(encode(res))
    return 0


def cmd_mark_delegate(args):
    path = test_gate.record_dispatch_marker(args.cwd, args.role, args.client_request_id)
    print(encode({"marked": bool(path), "path": str(path) if path else ""}))
    return 0


def cmd_install_hooks(args):
    harnesses = []
    if args.all:
        harnesses = ["claude", "antigravity", "codex"]
    else:
        if args.claude:
            harnesses.append("claude")
        if args.antigravity:
            harnesses.append("antigravity")
        if args.codex:
            harnesses.append("codex")
    if not harnesses:
        harnesses = ["claude", "antigravity", "codex"]
    mode = "check" if args.check else ("uninstall" if args.uninstall else "install")
    res = test_gate.manage_hooks(
        harnesses=harnesses,
        mode=mode,
        project_root=args.project,
        home_dir=args.home,
        script_path=Path(__file__).resolve(),
    )
    if res.get("warning"):
        sys.stderr.write("t3-test-gate: warning: " + res["warning"] + "\n")
    print(encode(res))
    return 0 if res["ok"] else 1


def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="op", required=True)

    c = sub.add_parser("hook", help="PreToolUse hook handler (reads JSON on stdin)")
    c.add_argument("--harness", choices=("auto", "claude", "antigravity", "codex"), default="auto")

    c = sub.add_parser("check", help="Check whether a command is allowed in the current worktree")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--command", help="shell command string")
    c.add_argument("--json", action="store_true")
    c.add_argument("--dry-run", action="store_true")
    c.add_argument("cmd", nargs=argparse.REMAINDER)

    c = sub.add_parser("run", help="Managed test execution wrapper with hard gate & auto-recording")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--command", help="shell command string")
    c.add_argument("--final-check", action="store_true", help="Require active final-gate lease (never fall back to unmanaged execution)")
    c.add_argument("--quiet-timeout", metavar="SECONDS",
                   help="End the command after this time without output, 0..86400, 0 disables it (default 600)")
    c.add_argument("--wall-timeout", metavar="SECONDS",
                   help="End the command after this total time, 0..86400, 0 disables it (default 1800)")
    c.add_argument("cmd", nargs=argparse.REMAINDER)

    c = sub.add_parser("status", help="Show current governing test-gate status")
    c.add_argument("--cwd", default=os.getcwd())

    c = sub.add_parser("unlock-final", help="Unlock final-gate lease for current clean HEAD")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--purpose", choices=("stage3-final", "stage2-final", "direct-final", "standard-final"), required=True)
    c.add_argument("--reason", required=True)
    c.add_argument("--allow-repo-wide", action="store_true")
    c.add_argument("--max-runs", type=int, default=4)
    c.add_argument("--ttl", type=int, default=0)
    c.add_argument("--base", help="CR base ref override when verifying stage3-final")
    c.add_argument("--target-command", help="Optional target command when unlocking repo-wide recovery")

    c = sub.add_parser("grant-override", help="Explicit audited override lease for current HEAD")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--reason", required=True)
    c.add_argument("--allow-repo-wide", action="store_true")
    c.add_argument("--allow-planning-baseline", action="store_true",
                   help="Stage 1 diagnostics only. Results cannot satisfy final verification.")
    c.add_argument("--runs", type=int, default=1)
    c.add_argument("--ttl", type=int, default=1800)

    c = sub.add_parser("abort-run", help="Clear a dead activeRun (or kill+wait with --kill) and revoke lease")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--run-id", help="Optional expected runId")
    c.add_argument("--kill", action="store_true", help="Terminate live activeRun process before clearing")

    c = sub.add_parser("record-full-failure", help="Record an unexpected final-gate failure requiring root-cause diagnosis")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--command", required=True)
    c.add_argument("--tier", choices=("task-full", "repo-wide"), required=True)
    c.add_argument("--exit-code", type=int, default=1)
    c.add_argument("--duration-ms", type=int, default=0)

    c = sub.add_parser("record-failure-cause", help="Diagnose and clear a pending final-gate failure")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--category", choices=test_gate.FAILURE_CAUSES, required=True)
    c.add_argument("--summary", required=True)
    c.add_argument("--prevention", required=True)
    c.add_argument("--corrected-command", help="Required corrected command for category=invocation-error")
    c.add_argument("--reclassify-legacy", action="store_true", help="Reclassify legacy failure lacking captured evidence")
    c.add_argument("--evidence-file", help="Path to pre-execution rejection proof file for --reclassify-legacy")
    c.add_argument("--original-command", help="Original failed command matching archived commandHash when commandSummary is absent")

    c = sub.add_parser("mark-delegate", help="Write short-lived dispatch marker for immediate worktree delegate inheritance")
    c.add_argument("--cwd", default=os.getcwd())
    c.add_argument("--role", required=True)
    c.add_argument("--client-request-id", default="")

    c = sub.add_parser("install-hooks", help="Install, check, or uninstall PreToolUse test-gate hooks")
    c.add_argument("--claude", action="store_true")
    c.add_argument("--antigravity", action="store_true")
    c.add_argument("--codex", action="store_true")
    c.add_argument("--all", action="store_true")
    c.add_argument("--project", help="Install into project-local configs instead of user home")
    c.add_argument("--home", help="Override home directory (primarily for testing)")
    group = c.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--uninstall", action="store_true")
    return p


DISPATCH = {
    "hook": cmd_hook,
    "check": cmd_check,
    "run": cmd_run,
    "status": cmd_status,
    "unlock-final": cmd_unlock_final,
    "grant-override": cmd_grant_override,
    "abort-run": cmd_abort_run,
    "record-full-failure": cmd_record_full_failure,
    "record-failure-cause": cmd_record_failure_cause,
    "mark-delegate": cmd_mark_delegate,
    "install-hooks": cmd_install_hooks,
}


if __name__ == "__main__":
    try:
        parsed_args = build_parser().parse_args()
        sys.exit(DISPATCH[parsed_args.op](parsed_args))
    except RUN_ERRORS as exc:
        sys.exit("t3-test-gate: " + _run_failure(exc))
