"""The one accepted input: project roots, and Chinese texts that belong to exact decisions."""
import json
import re
import unicodedata

from communication.contracts import decode

from .screening import has_han, screen

BYTE_LIMIT = 1024 * 1024
ROOT_LIMIT = 200
PATH_LIMIT = 4096
TEXT_LIMIT = 200
LINE_LIMIT = 120

_KEY = re.compile("[0-9a-f]{64}")
_BIDI = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


class InputError(ValueError):
    """The input is refused. The message never holds a path or the refused text."""


def _require(ok, reason):
    if not ok:
        raise InputError(reason)


def _fields(value, where, *names):
    _require(isinstance(value, dict), f"{where} must be an object")
    _require(value.keys() <= set(names), f"{where} has an unknown field")


def _line(value, where):
    _require(isinstance(value, str), f"{where} must be a text")
    _require(len(value) <= LINE_LIMIT, f"{where} is longer than {LINE_LIMIT} characters")
    # Categories: control, surrogate, line and paragraph separator.
    _require(not any(unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") for char in value),
             f"{where} must be one line without control characters")
    _require(not _BIDI.search(value), f"{where} has a bidirectional control character")
    _require(has_han(value), f"{where} has no Chinese character")
    _require(screen(value) == value, f"{where} has a link, a local path or a credential")
    return value


def _root(value, where):
    _require(isinstance(value, str) and value.startswith("/"), f"{where} must be an absolute path")
    _require(len(value) <= PATH_LIMIT, f"{where} is longer than {PATH_LIMIT} characters")
    _require(not any(unicodedata.category(char) == "Cc" for char in value), f"{where} has a control character")
    return value


def validate(value):
    """Return the input as {"version", "roots", "texts"}. `serve` accepts everything that this returned."""
    _fields(value, "the input", "version", "roots", "texts")
    _require(type(value.get("version")) is int and value["version"] == 1, "the input version must be 1")
    roots, texts = value.get("roots"), value.get("texts", [])
    _require(isinstance(roots, list) and len(roots) <= ROOT_LIMIT, f"roots must be a list of at most {ROOT_LIMIT}")
    _require(isinstance(texts, list) and len(texts) <= TEXT_LIMIT, f"texts must be a list of at most {TEXT_LIMIT}")
    checked, keys = [], set()
    for number, item in enumerate(texts):
        where = f"texts[{number}]"
        _fields(item, where, "key", "question", "recommendation")
        key = item.get("key")
        _require(isinstance(key, str) and _KEY.fullmatch(key), f"{where}.key must be 64 lowercase hex digits")
        _require(key not in keys, f"{where}.key is repeated")
        keys.add(key)
        checked.append({"key": key, **{name: _line(item.get(name), f"{where}.{name}")
                                       for name in ("question", "recommendation")}})
    result = {"version": 1, "roots": [_root(item, f"roots[{number}]") for number, item in enumerate(roots)],
              "texts": checked}
    # loopback.launch sends exactly this form to the server, and escapes make it longer than the input.
    _require(len(json.dumps(result)) <= BYTE_LIMIT, "the input is larger than 1 MiB")
    return result


def read(stream):
    """Read and validate the input from a binary stream."""
    raw = stream.read(BYTE_LIMIT + 1)
    _require(len(raw) <= BYTE_LIMIT, "the input is larger than 1 MiB")
    try:
        value = decode(raw)
    except (ValueError, RecursionError):
        raise InputError("the input is not valid JSON") from None
    return validate(value)
