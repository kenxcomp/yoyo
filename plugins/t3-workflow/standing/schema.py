"""Validate against the frozen standing-*.schema.json files, so the code cannot drift from the contract.

Only the keywords those files use are supported; an unknown keyword is an error rather than a silent pass.
"""
from functools import lru_cache
import re

from communication.contracts import ROOT, decode, require

_ANNOTATIONS = {"$schema", "$defs", "title"}
_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}


@lru_cache(maxsize=None)
def load(name):
    return decode((ROOT / "references" / name).read_bytes())


def _is(value, name):
    # bool is an int subclass in Python but not in JSON.
    return type(value) is _TYPES[name]


def _same(left, right):
    return type(left) is type(right) and left == right


def _resolve(ref, document):
    name, _, pointer = ref.partition("#")
    document = name or document
    node = load(document)
    for part in pointer.strip("/").split("/") if pointer.strip("/") else ():
        node = node[part]
    return node, document


def _matches(value, spec, document, external):
    try:
        check(value, spec, document, external=external)
    except ValueError:
        return False
    return True


def _check_object(value, spec, document, where, external):
    props = spec.get("properties", {})
    for name in spec.get("required", ()):
        require(name in value, f"{where}: missing {name}")
    require(spec.get("minProperties", 0) <= len(value) <= spec.get("maxProperties", len(value)),
            f"{where}: invalid number of fields")
    extra = spec.get("additionalProperties", True)
    for name, item in value.items():
        if name in props:
            check(item, props[name], document, f"{where}.{name}", external)
        else:
            require(extra is not False, f"{where}: unexpected field {name[:64]!r}")
            if isinstance(extra, dict):
                check(item, extra, document, f"{where}.{name[:64]}", external)


def _check_array(value, spec, document, where, external):
    require(spec.get("minItems", 0) <= len(value) <= spec.get("maxItems", len(value)),
            f"{where}: invalid number of items")
    if spec.get("uniqueItems"):
        require(all(item not in value[:i] for i, item in enumerate(value)), f"{where}: duplicate item")
    if "items" in spec:
        for i, item in enumerate(value):
            check(item, spec["items"], document, f"{where}[{i}]", external)


def _check_string(value, spec, where):
    least = spec.get("minLength", 0)
    require("\x00" not in value and least <= len(value) <= spec.get("maxLength", len(value)),
            f"{where}: invalid text length")
    require(not least or value.strip(), f"{where}: blank text")
    # The patterns are anchored; fullmatch also rejects the newline that "$" alone would allow.
    require("pattern" not in spec or re.fullmatch(spec["pattern"], value), f"{where}: invalid format")


def check(value, spec, document, where="document", external=None):
    """Raise ValueError unless value satisfies spec. external maps a whole-file $ref to a validator."""
    for keyword in spec:
        require(keyword in _KEYWORDS or keyword in _ANNOTATIONS, f"unsupported schema keyword {keyword}")
    if "$ref" in spec:
        if external and spec["$ref"] in external:
            external[spec["$ref"]](value)
            return
        node, target = _resolve(spec["$ref"], document)
        check(value, node, target, where, external)
        return
    if "oneOf" in spec:
        hits = sum(_matches(value, option, document, external) for option in spec["oneOf"])
        require(hits == 1, f"{where}: matches no allowed form")
    if "type" in spec:
        names = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
        require(any(_is(value, name) for name in names), f"{where}: invalid type")
    if "const" in spec:
        require(_same(value, spec["const"]), f"{where}: invalid value")
    if "enum" in spec:
        require(any(_same(value, item) for item in spec["enum"]), f"{where}: invalid value")
    if "minimum" in spec:
        require(value >= spec["minimum"], f"{where}: value too small")
    if type(value) is dict:
        _check_object(value, spec, document, where, external)
    elif type(value) is list:
        _check_array(value, spec, document, where, external)
    elif type(value) is str:
        _check_string(value, spec, where)
    if "if" in spec and _matches(value, spec["if"], document, external):
        check(value, spec["then"], document, where, external)


_KEYWORDS = {
    "$ref", "oneOf", "type", "const", "enum", "minimum", "properties", "required", "additionalProperties",
    "minProperties", "maxProperties", "minItems", "maxItems", "uniqueItems", "items", "minLength", "maxLength",
    "pattern", "if", "then",
}


def validate(value, name, external=None):
    check(value, load(name), name, external=external)
    return value
