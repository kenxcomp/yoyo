"""Evidence of pure heavy builds, and which passes can satisfy or correct which failure.

Contract stub: every record is verification evidence.
"""
BUILD, VERIFICATION = "build", "verification"


def failure_kind(record):
    """What a recorded failure can be recovered with. A record without the key is never a build."""
    return VERIFICATION


def passes_for(test_gate, kind):
    """The pass records that can satisfy a failure of this kind."""
    return list(test_gate.get("verifiedFullRuns") or [])
