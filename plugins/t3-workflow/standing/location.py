"""Open standing and audit destinations below the state root without following symlinks (SR-I-17, SR-I-4).

Every new writer uses open_directory(): rules, receipts, confirmations, HTML reports, their locks, and the
session slot lock of a standing group permit. A refusal happens before anything is created and has no fallback.
"""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import secrets
import stat

from communication.group_store import lock_rank_guard, wait_flock

LOCK_TIMEOUT = 5.0
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
# macOS can report ENOENT to the losers when processes create the same name relative to a directory descriptor
# without O_EXCL. The next attempt finds the winner's file. A removed directory keeps failing, hence the bound.
_CREATE_ATTEMPTS = 5


class UnsafeLocation(ValueError):
    pass


class MissingLocation(UnsafeLocation):
    """The directory does not exist and the caller did not ask to create it."""


def state_base(repo):
    raw = os.environ.get("T3_AUTONOMOUS_STATE_DIR") or Path.home() / ".config/t3-workflow/autonomous"
    return Path(os.path.realpath(Path(repo) / raw))


def _identity(path):
    try:
        info = os.stat(path, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return info.st_dev, info.st_ino


def _refuse_checkout(path, checkouts):
    # Inodes as well as names: the same checkout can be spelled differently on a case-insensitive volume.
    names = {str(item) for item in checkouts}
    inodes = {_identity(item) for item in checkouts} - {None}
    for item in (path, *path.parents):
        if str(item) in names or _identity(item) in inodes:
            raise UnsafeLocation("the state location is inside a checkout of this project")


def _check_owner(info, what):
    if info.st_uid != os.getuid():
        raise UnsafeLocation(f"{what} has a foreign owner")


def _open_base(base, create):
    if create:
        # New directories get 0700; an existing root keeps its mode because it also holds released data.
        for item in reversed([base, *base.parents]):
            try:
                os.mkdir(item, 0o700)
            except FileExistsError:
                pass
            except OSError:
                if not item.is_dir():
                    raise
    try:
        fd = os.open(base, _DIR_FLAGS)
    except FileNotFoundError:
        raise MissingLocation("the state root does not exist") from None
    except OSError as exc:
        raise UnsafeLocation(f"cannot open the state root: {exc.strerror}") from exc
    try:
        _check_owner(os.fstat(fd), "the state root")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_child(parent, name, *, create, tighten):
    for attempt in range(2):
        try:
            fd = os.open(name, _DIR_FLAGS, dir_fd=parent)
            break
        except FileNotFoundError:
            if not create or attempt:
                raise MissingLocation(f"{name} does not exist") from None
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UnsafeLocation(f"{name} is a symlink or not a directory") from exc
            raise UnsafeLocation(f"cannot open {name}: {exc.strerror}") from exc
    try:
        info = os.fstat(fd)
        _check_owner(info, name)
        if info.st_mode & 0o077:
            if not tighten:
                raise UnsafeLocation(f"{name} is accessible to other users")
            if create:
                os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


class Directory:
    """An open private directory. All file access is relative to its descriptor."""

    def __init__(self, fd, path):
        self.fd, self.path = fd, path

    def _open_file(self, name, flags):
        shared_create = (flags & (os.O_CREAT | os.O_EXCL)) == os.O_CREAT
        remaining = _CREATE_ATTEMPTS if shared_create else 1
        while True:
            remaining -= 1
            try:
                fd = os.open(name, flags | _FILE_FLAGS, 0o600, dir_fd=self.fd)
                break
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise UnsafeLocation(f"{name} is a symlink") from exc
                if exc.errno != errno.ENOENT or not remaining:
                    raise
        try:
            info = os.fstat(fd)
            _check_owner(info, name)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise UnsafeLocation(f"{name} is not a private regular file")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def names(self):
        return sorted(os.listdir(self.fd))

    def modified_ns(self, name):
        return os.stat(name, dir_fd=self.fd, follow_symlinks=False).st_mtime_ns

    def read(self, name, limit):
        """Return the file's bytes, or None when it does not exist."""
        try:
            fd = self._open_file(name, os.O_RDONLY)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise UnsafeLocation(f"{name} is too large")
        return data

    @contextmanager
    def _temporary(self, data):
        name = f".tmp-{secrets.token_hex(8)}"
        fd = self._open_file(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            yield name
        finally:
            try:
                os.unlink(name, dir_fd=self.fd)
            except FileNotFoundError:
                pass

    def publish(self, name, data):
        """Create-only publication. False when the name already exists. Call sync_to_root() before relying on it."""
        with self._temporary(data) as tmp:
            try:
                os.link(tmp, name, src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
            except FileExistsError:
                return False
        return True

    def replace(self, name, data):
        """Atomic replacement. Call sync_to_root() before acknowledging it."""
        with self._temporary(data) as tmp:
            os.replace(tmp, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def sync_to_root(self):
        """Durability barrier. It never stops early: nothing proves what an interrupted process left unsynced."""
        os.fsync(self.fd)
        for item in self.path.parents:
            fd = os.open(item, _DIR_FLAGS)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    @contextmanager
    def lock(self, name, kind, *, timeout=None):
        with lock_rank_guard(kind):
            fd = self._open_file(name, os.O_RDWR | os.O_CREAT)
            try:
                wait_flock(fd, kind, timeout=LOCK_TIMEOUT if timeout is None else timeout)
                yield
            finally:
                os.close(fd)


@contextmanager
def open_directory(ctx, *parts, create=False):
    """Yield the Directory <base>/<parts>. Raises MissingLocation unless create is set.

    Only the project directory may have a wider mode, because released code made it 0755. It is tightened when
    creating and tolerated when reading.
    """
    for name in parts:
        if name in ("", ".", "..") or "/" in name or "\x00" in name:
            raise UnsafeLocation("invalid directory name")
    path = ctx.base.joinpath(*parts)
    _refuse_checkout(path, ctx.checkouts)
    fd = _open_base(ctx.base, create)
    try:
        for name in parts:
            child = _open_child(fd, name, create=create, tighten=name == ctx.project_key)
            os.close(fd)
            fd = child
        yield Directory(fd, path)
    finally:
        os.close(fd)
