"""Everything that talks to `origin`: its one destination, the observation of its branches and the push of a deletion.

The URL can hold credentials. Only its digest, the host and the repository name ever leave this module.
"""
from dataclasses import dataclass, field
import os
import signal
import subprocess
from urllib.parse import urlsplit

from communication.contracts import digest
from retirement import gitfacts

NETWORK_SECONDS = 60
HEADS = "refs/heads/"
_SHA_LENGTHS = (40, 64)


class Unavailable(ValueError):
    """No usable answer about origin, with the reason code of the targets."""

    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True)
class Destination:
    url: str = field(repr=False)
    digest: str
    routing: str                # digest of the configuration that decides where a push goes
    host: str = None            # None for a URL that is no hosted repository
    repository: str = None

    @property
    def hosted(self):
        return (self.host, self.repository) if self.host else None


@dataclass(frozen=True)
class Origin:
    """One observation of the destination."""
    destination: str
    routing: str
    host: str
    repository: str
    default: str                # the default branch, or None when the server names none
    tips: dict                  # {branch: commit} of the observed branches

    def tip(self, branch):
        return self.tips.get(branch)


class Network:
    """Git with the transport and credential settings of the caller.

    `environment` was captured before `isolate_environment()`. The variables that bind Git to one repository are removed,
    so a caller inside a hook cannot lead a command elsewhere."""

    def __init__(self, environment):
        self._caller, self._ready = dict(environment), None

    @property
    def environment(self):
        if self._ready is None:
            local = gitfacts.git_line("/", "rev-parse", "--local-env-vars").split()
            kept = {name: value for name, value in self._caller.items() if name not in (*local, "GIT_NAMESPACE")}
            self._ready = {**kept, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        return self._ready

    def run(self, main, *args, ok=(0,)):
        """The output of one Git command, or Unavailable. Nothing of its error text is kept."""
        try:
            proc = subprocess.Popen(["git", "-C", main, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, env=self.environment, start_new_session=True)
        except OSError as exc:
            raise Unavailable("remote_unreachable", f"git {args[0]} failed: {type(exc).__name__}") from None
        with proc:
            try:
                output, _none = proc.communicate(timeout=NETWORK_SECONDS)
            except subprocess.TimeoutExpired:
                # The transport is a child of Git and would keep the pipe open.
                os.killpg(proc.pid, signal.SIGKILL)
                raise Unavailable("remote_unreachable", f"git {args[0]} gave no answer in time") from None
        if proc.returncode not in ok:
            raise Unavailable("remote_unreachable", f"git {args[0]} failed")
        return proc.returncode, os.fsdecode(output)


def _values(network, main, *args):
    """{name: [value]} of `git config -z` for the matching names."""
    _code, text = network.run(main, "config", "-z", *args, ok=(0, 1))
    found = {}
    for row in filter(None, text.split("\0")):
        name, _, value = row.partition("\n")
        found.setdefault(name, []).append(value)
    return found


def _ambiguous(detail):
    return Unavailable("remote_destination_ambiguous", detail)


def _urls(network, main, *options):
    code, text = network.run(main, "remote", "get-url", "--all", *options, "origin", ok=(0, 1, 2, 128))
    if code != 0 or not text:
        return []
    # Git terminates each emitted URL with a single '\n'; stripping exactly one trailing '\n'
    # preserves any embedded or trailing newline in a configured URL so destination() rejects it.
    body = text[:-1] if text.endswith("\n") else text
    return body.split("\n")


_DEFAULT_PORTS = {"https": 443, "ssh": 22}
_HOSTED_EQUIVALENT = frozenset({"github.com", "gitlab.com", "bitbucket.org"})


def _hosted_identity(url):
    """Canonical (host, full lowercase path) for known case-insensitive Git hosts, else None.

    Generic SSH and custom remotes require exact literal URL equality because login names,
    `.git` suffixes, path case, ports, and leading slashes can select distinct repositories.
    """
    if "://" in url:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        if scheme not in _DEFAULT_PORTS or parsed.query or parsed.fragment or not parsed.hostname:
            return None
        try:
            port = parsed.port
        except ValueError:
            return None
        host = parsed.hostname.lower()
        if host not in _HOSTED_EQUIVALENT or port not in (None, _DEFAULT_PORTS[scheme]):
            return None
        path = parsed.path
    else:
        authority, colon, path = url.partition(":")
        if not colon or "/" in authority or path.startswith("/"):
            return None
        host = authority.rpartition("@")[2].strip().lower()
        if host not in _HOSTED_EQUIVALENT or ":" in host:
            return None
    if "?" in path or "#" in path:
        return None
    raw = path.strip("/").removesuffix(".git")
    parts = raw.split("/")
    if len(parts) < 2 or any(part in ("", ".", "..") for part in parts):
        return None
    return host, "/".join(parts).lower()


def _same_repository(fetch, push):
    if fetch == push:
        return True
    ours, theirs = _hosted_identity(fetch), _hosted_identity(push)
    return ours is not None and ours == theirs


def destination(network, main):
    """The one literal URL that a fetch and a push of origin mean, or None without an origin."""
    settings = _values(network, main, "--get-regexp", r"^(url|remote)\.")
    own = {name: value for name, value in settings.items() if name.startswith("remote.origin.")}
    if not own:
        return None
    if any(value[-1].lower() not in ("false", "no", "off", "0") for name, value in own.items()
           if name == "remote.origin.mirror"):
        raise _ambiguous("origin is a mirror")
    if any(not value or "\n" in value or "\r" in value
           for name in ("remote.origin.url", "remote.origin.pushurl") for value in own.get(name, ())):
        raise _ambiguous("origin URL is empty or contains a line break")
    fetch, push = _urls(network, main), _urls(network, main, "--push")
    if (len(fetch) != 1 or len(push) != 1 or not fetch[0] or not push[0]
            or any("\n" in u or "\r" in u for u in (fetch[0], push[0]))
            or not _same_repository(fetch[0], push[0])):
        raise _ambiguous("origin has no single URL for fetch and push")
    url = push[0]
    rewrites = [prefix for name, values in settings.items() if name.startswith("url.")
                and name.lower().endswith((".insteadof", ".pushinsteadof")) for prefix in values]
    if url.startswith("-") or any(url.startswith(prefix) for prefix in rewrites):
        raise _ambiguous("the configuration would rewrite the URL of origin once more")
    if any(name.startswith(f"remote.{url}.") for name in settings):
        # Git would apply these settings to a command that names the URL.
        raise _ambiguous("another remote has the URL of origin as its name")
    routing = {name: value for name, value in settings.items() if name.startswith("url.") or name in own}
    host, repository = gitfacts.hosted_repository(url) or (None, None)
    return Destination(url, digest(url), digest(routing), host, repository)


def observe(network, main, target, branches=None):
    """The default branch and the tips of these branches, or of all, with one read of the literal URL."""
    patterns = [HEADS + "*"] if branches is None else [HEADS + name for name in dict.fromkeys(branches)]
    _code, text = network.run(main, "ls-remote", "--symref", target.url, "HEAD", *patterns)
    default, tips = None, {}
    for line in text.split("\n"):
        value, _, name = line.partition("\t")
        if name == "HEAD" and value.startswith("ref: " + HEADS):
            default = value.removeprefix("ref: " + HEADS)
        elif name.startswith(HEADS) and len(value) in _SHA_LENGTHS:
            # A pattern also matches the end of a longer name.
            branch = name.removeprefix(HEADS)
            if branches is None or branch in branches:
                tips[branch] = value
    return Origin(target.digest, target.routing, target.host, target.repository, default, tips)


def delete_command(main, target, branch, expected):
    """The push that deletes the branch only at the expected commit."""
    ref = HEADS + branch
    return ["git", "-C", main, "push", "--porcelain", "--no-follow-tags", "--no-recurse-submodules",
            f"--force-with-lease={ref}:{expected}", target.url, f":{ref}"]
