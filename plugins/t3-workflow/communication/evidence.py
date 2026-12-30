"""Render registered evidence without interpreting arbitrary test output as a pass."""
import json
from .contracts import require


def index(head, state, *, dirty=False):
    cal = state["planCalibration"]
    cr = state["crState"]
    meta = state["taskMeta"]
    tg = state.get("testGate") or {}
    result = dict(head=head, stage=state["stage"], plan=meta["taskDir"] or meta["planDocRef"],
                  planCommit=meta["planCommitSha"], required=meta["completionEvidence"],
                  calibration=cal["status"], recordedTests=cal["verifiedTests"],
                  expectedIds=cal["expectedTestIds"] or meta["expectedTestIds"],
                  redToGreen=cal["redToGreenEvidence"], delivery=cr,
                  retained={k: len(v) for k, v in state["ownership"].items()},
                  testGate=dict(
                      scope=tg.get("scope", "focused-only"),
                      verifiedFullRuns=tg.get("verifiedFullRuns", []),
                      buildRuns=tg.get("buildRuns", []),
                      cancelledRuns=tg.get("cancelledRuns", []),
                      pendingFailureDiagnosis=tg.get("pendingFailureDiagnosis"),
                      failureHistory=tg.get("failureHistory", []),
                      blockedCount=tg.get("blockedCount", 0),
                      overrideCount=len(tg.get("overrides", [])),
                  ))
    for name, sha in (("calibrationHead", cal["implementedSha"]),
                      ("reviewHead", cr["lastReviewedHead"]), ("verificationHead", cr["verifiedSha"])):
        result[name] = "unrecorded" if not sha else ("current" if sha == head and not dirty else "stale")
    return result


def render(result):
    lines = ["# Workflow evidence", ""]
    for key, value in result.items():
        require(key.isidentifier(), "bad evidence key")
        # Indented code keeps untrusted test descriptions out of Markdown links/HTML.
        lines.extend(["## " + key, ""])
        body = json.dumps(value, ensure_ascii=False, indent=2)
        lines.extend("    " + s for s in body.splitlines())
        lines.append("")
    return "\n".join(lines)
