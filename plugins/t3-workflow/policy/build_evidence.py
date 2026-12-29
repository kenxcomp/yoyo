"""Evidence of pure heavy builds, and which passes can satisfy or correct which failure.

A pass of a pure heavy build is stored in `testGate.buildRuns` and nowhere else. A reader of `verifiedFullRuns`
therefore never takes a build for a test, also when it does not know builds.
"""
BUILD, VERIFICATION = "build", "verification"


def failure_kind(record):
    """What a recorded failure can be recovered with. A record without the key is never a build.

    The key is missing in records of older versions. Neither their tier nor the command proves a build, because the
    policy could have been another one at that time."""
    return BUILD if record.get("evidenceKind") == BUILD else VERIFICATION


def passes_for(test_gate, kind):
    """The pass records that can satisfy a failure of this kind."""
    passes = list(test_gate.get("verifiedFullRuns") or [])
    return passes + list(test_gate.get("buildRuns") or []) if kind == BUILD else passes


def record_pass(test_gate, entry, kind, reason):
    """Store the pass of a managed run in the list of its kind. Returns the stored entry."""
    if kind != BUILD:
        test_gate["verifiedFullRuns"].append(entry)
        return entry
    entry = dict(entry, reason=reason)
    test_gate["buildRuns"] = [*(test_gate.get("buildRuns") or []), entry]
    return entry


def passed_build(test_gate, head_sha, suite_key):
    """The latest pass of exactly this build on this HEAD, else None."""
    return next((entry for entry in reversed(test_gate.get("buildRuns") or [])
                 if entry.get("headSha") == head_sha and suite_key and entry.get("commandHash") == suite_key), None)
