"""One read-only detector: which T3 Code runs, and whether the Yoyo frontend is connected (contract, section 8)."""
from datetime import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import time

from standing.location import UnsafeLocation

from . import CONTRACT, paths

MINIMUM, APP = "0.1.17", "yoyo-t3-frontend"
FILE_LIMIT, CLOCK_STEP = 1024 * 1024, 1
_SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
                     r"(-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
                     r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", re.ASCII)
FALLBACK = {name: {"kind": kind, "skill": skill} for name, kind, skill in (
    ("hub", "chat", "t3-kerrigan"), ("groups", "chat", "t3-branch-coordinator"),
    ("audit", "panel", "t3-autonomous-mode"), ("retry", "panel", "t3-retry"), ("models", "panel", "t3-model-settings"))}


def supported(version):
    """Whether a SemVer is at least MINIMUM, or None for another text. A pre-release is below its release."""
    found = _SEMVER.fullmatch(version) if isinstance(version, str) and len(version) <= 200 else None
    if not found:
        return None
    numbers, floor = tuple(map(int, found.groups()[:3])), tuple(map(int, MINIMUM.split(".")))
    return numbers > floor or numbers == floor and not found[4]


def _load(path):
    """The object in a bounded regular file. Raises FileNotFoundError, or ValueError for anything unusable."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(FILE_LIMIT + 1) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
        data = json.loads(raw) if len(raw) <= FILE_LIMIT else None
    except FileNotFoundError:
        raise
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise ValueError("unreadable")
    return data


def _seconds(value):
    if type(value) in (int, float):
        return value / 1000 if value > 1e11 else value
    return datetime.fromisoformat(re.sub(r"\.\d+", "", value).replace("Z", "+00:00")).timestamp()


def runtime(home):
    """The version text of the running server, or None without a live process that wrote the record."""
    try:
        data = _load(home / "userdata/server-runtime.json")
        written = _seconds(data["startedAt"])
        if type(data["pid"]) is not int or data["pid"] <= 0:
            return None
        process = paths.started(data["pid"], timeout=1)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None
    # `ps` knows whole seconds only. A later start means that another process has this number now.
    return data.get("serverVersion", "") if process and process[1] <= written + CLOCK_STEP else None


def frontend(home):
    """(kind, value) of the configured custom frontend, (None, None) without one. Damage raises ValueError."""
    try:
        data = _load(home / "userdata/desktop-settings.json")
    except FileNotFoundError:
        return None, None
    if "customFrontend" not in data:
        return None, None
    value = data["customFrontend"]
    if isinstance(value, dict) and all(isinstance(item, str) and item for item in value.values()):
        for kind, names in (("directory", {"directory"}), ("server", {"server", "publicKey"})):
            if set(value) == names:
                return kind, value
    raise ValueError("invalid customFrontend")


def frontend_digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()


def _is_other(kind, value):
    """Whether a readable frontend folder says that it is not ours. It never proves that it is."""
    if kind != "directory" or not os.path.isdir(value["directory"]) or not os.access(value["directory"], os.R_OK):
        return False
    try:
        return _load(Path(value["directory"]) / "yoyo-frontend.json").get("appId") != APP
    except (OSError, ValueError):
        return True


def detect(gate=None, installed=None):
    """The capability object. `gate` has the leases of the running service, None when no service runs."""
    home, link = paths.t3_home(), None
    version, kind, value, damaged = runtime(home), None, None, False
    good = supported(version)
    try:
        kind, value = frontend(home)
    except (OSError, ValueError):
        damaged = True
    if gate and kind:
        link = gate.connection(frontend_digest(value))
    reasons = (
        (version is None, "runtime_unknown"), (good is None, "version_unknown"), (not good, "version_unsupported"),
        (damaged, "frontend_unknown"), (kind is None, "frontend_not_configured"),
        (link and link["connected"], "connected"), (link and link["mismatch"], "contract_mismatch"),
        (kind and _is_other(kind, value), "other_frontend"), (gate is None, "service_unavailable"),
        (link and link["expired"], "connection_expired"), (True, "consumer_not_connected"))
    reason = next(name for found, name in reasons if found)
    return {"mode": "embedded" if reason == "connected" else "fallback", "reason": reason, "contractVersion": CONTRACT,
            "t3": {"version": version if good is not None else None, "source": "runtime" if good is not None else None,
                   "supported": bool(good), "minimum": MINIMUM, "installedVersion": installed},
            "frontend": {"configured": kind is not None, "kind": kind},
            "connection": {"lease": bool(link and link["lease"]), "hello": bool(link and link["hello"])},
            "fallback": FALLBACK}


# ---- the command ----
def _from_service():
    """What the running service says about itself, or None. Its health route renews nothing."""
    try:
        directory = paths.open_runtime()
    except (UnsafeLocation, OSError):
        return None
    try:
        record = paths.discovery(directory)
    finally:
        paths.close(directory)
    if record is None:
        return None
    connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=1)
    try:
        connection.request("GET", "/v1/health", headers={"Origin": "t3code://app",
                                                         "Authorization": f"Bearer {record['bearer']}"})
        reply = json.loads(connection.getresponse().read(FILE_LIMIT))
        return reply["data"]["capability"] if reply["instanceId"] == record["instanceId"] else None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def command():
    end, installed = time.monotonic() + 2.5, None
    try:
        # Diagnostics only. It answers for example `t3 v0.1.17`.
        probe = subprocess.Popen(["t3", "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True, cwd="/", start_new_session=True)
    except OSError:
        probe = None
    result = _from_service() or detect()
    if probe:
        try:
            words = probe.communicate(timeout=max(0.1, end - time.monotonic()))[0][:1000].split()
            installed = next((word.lstrip("v") for word in words if supported(word.lstrip("v")) is not None), None)
        except subprocess.TimeoutExpired:
            os.killpg(probe.pid, signal.SIGKILL)
        except ValueError:
            pass
    result["t3"]["installedVersion"] = installed
    return {"outcome": "capability", **result}
