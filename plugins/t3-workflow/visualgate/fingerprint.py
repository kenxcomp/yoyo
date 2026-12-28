"""Which committed files can change the screen, and one digest over them."""
from fnmatch import fnmatchcase
import hashlib
import re

from communication.contracts import digest

from .contract import git_bytes

NEVER = (".trellis/", ".github/")
# Files the running app reads. They count wherever they are, also below a test folder or a nonUiPaths prefix.
RUNTIME = frozenset(
    "css scss sass less styl html htm xhtml storyboard xib png jpg jpeg gif webp svg avif heic heif bmp tif tiff ico icns "
    "pdf ttf otf ttc woff woff2 eot strings stringsdict xcstrings json yaml yml toml xml plist".split())
CATALOGS = re.compile(r"\.(?:xcassets|lproj)/", re.IGNORECASE)
ROOT_DOCS = re.compile(r"(?:(?:README|CHANGELOG|LICENSE)(?:[._-][^/]*)?|AGENTS\.md|CLAUDE\.md)", re.IGNORECASE)
TEST_FOLDERS = re.compile(r"(?:tests?|[^/]*Tests)/|(?:.*/)?__tests__/")
TEST_FILES = ("*.test.*", "*.spec.*", "test_*.py", "*_test.go")
POLICY = digest([1, NEVER, sorted(RUNTIME), CATALOGS.pattern, ROOT_DOCS.pattern, TEST_FOLDERS.pattern, TEST_FILES])


def relevant(path, non_ui_paths=()):
    if path.startswith(NEVER):
        return False
    name = path.rsplit("/", 1)[-1]
    if ("." in name and name.rsplit(".", 1)[1].lower() in RUNTIME) or CATALOGS.search(path):
        return True
    return not (ROOT_DOCS.fullmatch(path) or TEST_FOLDERS.match(path) or path.startswith(tuple(non_ui_paths))
                or any(fnmatchcase(name, pattern) for pattern in TEST_FILES))


def of_commit(root, commit, non_ui_paths=()):
    listing = git_bytes(root, "ls-tree", "-r", "-z", "--full-tree", "--end-of-options", commit)
    total = hashlib.sha256(digest([POLICY, sorted(non_ui_paths)]).encode())
    for record in sorted(filter(None, listing.split(b"\0"))):
        if relevant(record.split(b"\t", 1)[1].decode("utf-8", "surrogateescape"), non_ui_paths):
            total.update(record + b"\0")
    return total.hexdigest()
