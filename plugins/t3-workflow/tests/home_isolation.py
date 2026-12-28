"""Give one test a private HOME before it starts Git, a bootstrap or a recorder."""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch


def isolate_home(case, *, metrics=False):
    """Replace HOME for `case` and return the new directory. Call it first in setUp or setUpClass.

    Collection is off by default. Pass `metrics=True` in a fixture that tests recording: its rows
    then go to the private store. The previous environment returns when the test or class ends.
    """
    cleanup = case.addClassCleanup if isinstance(case, type) else case.addCleanup
    folder = tempfile.TemporaryDirectory(prefix="t3-test-home-")
    cleanup(folder.cleanup)
    home = Path(folder.name).resolve()
    env = patch.dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                     XDG_DATA_HOME=str(home / ".local/share"),
                     T3_WORKFLOW_METRICS="1" if metrics else "0")
    env.start()
    cleanup(env.stop)
    # A caller's workflow or preference files must not reach the test either.
    for name in ("T3_MODEL_WORKFLOW", "T3_AUTONOMOUS_STATE_DIR"):
        os.environ.pop(name, None)
    return home
