"""The fixed prompt of the Judge, and the verdict that code computes from its reply."""
import json
import re

from communication.contracts import ROOT, decode, encode

from .contract import RULES, Refusal, cells, fences

DIMENSIONS = ("proportion", "spacing", "navigation", "clipping", "theme", "settled", "chrome")
RETRY = "run judge-start --drop, then judge once again with the other role"


def prompt(contract, rules, items, run):
    schema = (ROOT / "references/visual-judge.schema.json").read_text(encoding="utf-8")
    listed = {k: contract[k] for k in ("platform", "fixedSize", "prototypeViewport", "viewports", "states", "themes")}
    return "\n".join([
        "You are an independent visual fidelity Judge. Work read-only and start no subagent. You did not build this screen.",
        "Open each design file and each capture as an image. Compare every capture with the design and with the rules.",
        "If you cannot see the images, say so instead of returning a verdict.",
        "", "Design files:", *(f"- {d['path']}" for d in contract["designs"]),
        "", "Contract: " + encode(listed),
        "Rules for sizes the design does not show:", *(f"- {name}: {rules.get(name) or 'none'}" for name in RULES),
        "", "Captures, one for each cell <viewport>/<state>/<theme>:",
        *(f"- {i['cell']}: {i['path']} ({i['width']}x{i['height']} pixels, scale {i['scale']})" for i in items),
        "", "For every cell describe in `observed` what the image shows, then give pass or fail for each dimension:",
        "proportion (proportion and balance, also in the large window), spacing (spacing and alignment), navigation "
        "(navigation and controls complete), clipping (nothing clipped, truncated or overlapping), theme (readable in this "
        "theme), settled (no loading state or running animation), chrome (window frame complete).",
        "Each failed dimension needs a finding with severity `blocking` for that cell and dimension. Report smaller "
        "differences as `minor`. The verdict is PASS only if every dimension of every cell passes and no finding is "
        "blocking.",
        "", "Return only one JSON object that follows this schema, with exactly these values:",
        encode({"v": 1, "nonce": run["nonce"], "captureDigest": run["captureDigest"]}),
        json.dumps(decode(schema), ensure_ascii=False, separators=(",", ":")),
    ])


def _invalid(message):
    raise Refusal("reply_invalid", message, RETRY)


def matches(value, spec, root):
    """Whether `value` follows the subset of JSON Schema that the reply schema uses."""
    if "$ref" in spec:
        spec = root["$defs"][spec["$ref"].rsplit("/", 1)[1]]
    if "const" in spec:
        return type(value) is type(spec["const"]) and value == spec["const"]
    if "enum" in spec:
        return isinstance(value, str) and value in spec["enum"]
    if spec["type"] == "string":
        return isinstance(value, str) and re.search(spec["pattern"], value) is not None
    if spec["type"] == "array":
        return (isinstance(value, list) and len(value) >= spec.get("minItems", 0)
                and all(matches(item, spec["items"], root) for item in value))
    return (isinstance(value, dict) and set(value) == set(spec["required"])
            and all(matches(value[key], sub, root) for key, sub in spec["properties"].items()))


def parse(raw):
    try:
        text = raw.decode("utf-8")
        blocks = fences(text)
        if blocks:
            if len(blocks) != 1 or blocks[0][1] is None:
                raise ValueError
            text = blocks[0][1]
        reply = decode(text)
        if isinstance(reply, dict):
            return reply
    except (ValueError, RecursionError):
        pass
    _invalid("the reply is not one JSON object, alone or in one fenced block")


def verdict(raw, contract, run):
    """(PASS or FAIL, findings) of the reply to `run`."""
    reply = parse(raw)
    if any(isinstance(reply.get(k), str) and reply[k].strip() and reply[k] != run[k] for k in ("nonce", "captureDigest")):
        raise Refusal("reply_foreign", "the reply belongs to another run", "save the reply of the delegate of this run")
    schema = decode((ROOT / "references/visual-judge.schema.json").read_bytes())
    if not matches(reply, schema, schema):
        _invalid("the reply does not follow visual-judge.schema.json")
    judged = [item["cell"] for item in reply["cells"]]
    if sorted(judged) != sorted(cells(contract)):
        _invalid("the reply does not have every cell exactly once")
    findings = reply["findings"]
    if len({f["id"] for f in findings}) != len(findings) or not {f["cell"] for f in findings} <= set(judged):
        _invalid("a finding has a repeated ID or an unknown cell")
    blocking = {(f["cell"], f["dimension"]) for f in findings if f["severity"] == "blocking"}
    failed = {(i["cell"], name) for i in reply["cells"] for name in DIMENSIONS if i["dimensions"][name] == "fail"}
    if not failed <= blocking:
        _invalid("a failed dimension has no blocking finding")
    computed = "FAIL" if failed or blocking else "PASS"
    if reply["verdict"] != computed:
        _invalid(f"the reply says {reply['verdict']}, but its cells and findings give {computed}")
    return computed, findings
