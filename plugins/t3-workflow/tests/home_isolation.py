"""Give one test a private HOME before it starts Git, a bootstrap or a recorder."""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch


def isolate_home(case, *, metrics=False):
    """Replace HOME (and Windows USERPROFILE/HOMEDRIVE/HOMEPATH) for `case` and return the new directory.

    Call it first in setUp or setUpClass.
    Collection is off by default (`metrics=False` -> "0"). Pass `metrics=True` for "1", or `metrics=None` to leave
    `T3_WORKFLOW_METRICS` unset so file-backed opt-in can be tested. The previous environment returns when the test
    or class ends.
    """
    cleanup = case.addClassCleanup if isinstance(case, type) else case.addCleanup
    folder = tempfile.TemporaryDirectory(prefix="t3-test-home-")
    cleanup(folder.cleanup)
    home = Path(folder.name).resolve()
    updates = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
    }
    if metrics is not None:
        updates["T3_WORKFLOW_METRICS"] = "1" if metrics else "0"
    env = patch.dict(os.environ, updates)
    env.start()
    cleanup(env.stop)
    if metrics is None:
        os.environ.pop("T3_WORKFLOW_METRICS", None)
    # Prevent Windows Path.home() from consulting inherited HOMEDRIVE/HOMEPATH over USERPROFILE.
    for name in ("HOMEDRIVE", "HOMEPATH", "T3_MODEL_WORKFLOW", "T3_AUTONOMOUS_STATE_DIR"):
        os.environ.pop(name, None)
    return home
