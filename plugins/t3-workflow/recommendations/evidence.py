"""Strict, bounded public evidence format. Never consume precomputed rankings."""
from datetime import date, datetime, timezone
import json
import re
from urllib.parse import urlsplit


GROUPS = {"DESIGNERS", "PLAN_COUNCIL", "CR_COUNCIL"}
LEGACY_14_ROLES = GROUPS | {"HANDOFF", "HOST", "UI_A", "UI_B", "BLUE", "RED", "RED_LOGIC",
                            "ARBITER", "JUDGE", "PLAN_REVIEWER", "CR_REVIEWER", "COORDINATOR"}
ROLES = LEGACY_14_ROLES | {"DISPATCHER"}
PROBLEMS = ("routine", "design", "implementation", "debugging", "concurrency", "testing", "review")
OPTIONS = ("effort", "reasoningEffort", "thought_level")
CASE_KINDS = ("trials", "leaderboard")
LIMIT = 4 * 1024 * 1024


def today():
    return datetime.now(timezone.utc).date()


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def decode(stream):
    def unique(items):
        obj = dict(items)
        check(len(obj) == len(items), "Duplicate field")
        return obj

    raw = stream.read(LIMIT + 1)
    check(len(raw) <= LIMIT, "Evidence exceeds 4 MiB")
    def reject(_):
        raise ValueError("Non-finite JSON number")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject)


def fields(obj, expected):
    check(isinstance(obj, dict) and obj.keys() == set(expected.split()), "Expected fields " + expected)


def rows(items, maximum):
    check(isinstance(items, list) and 0 < len(items) <= maximum, "Missing or oversized list")
    return items


def label(value):
    check(isinstance(value, str) and value.isprintable() and value.strip() == value
          and 1 <= len(value) <= 256, "Invalid label")


def identifier(value, model=False):
    allowed = r"[\w.][\w./+-]{0,127}" if model else r"[\w.][\w.+-]{0,127}"
    check(isinstance(value, str) and re.fullmatch(allowed, value)
          and value.lower() not in {"unknown", "latest", "default", "null", ".", ".."},
          "Invalid identifier")


def integer(number, minimum=0, maximum=10**9):
    check(type(number) is int and minimum <= number <= maximum, "Invalid count, cost or threshold")


def number(value, minimum=0, maximum=10**9):
    check(type(value) in (int, float) and minimum <= value <= maximum, "Invalid score or threshold")


def date_field(value, cutoff):
    check(isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", value)
          and date.fromisoformat(value) <= cutoff, "Invalid or future date")
    return date.fromisoformat(value)


def sources(items, as_of):
    kinds = set()
    citations = set()
    for source in rows(items, 12):
        fields(source, "kind url date")
        date_field(source["date"], as_of)
        check(source["kind"] in ("official", "price", "benchmark", "community"), "Invalid source type")
        kinds.add(source["kind"])
        url = source["url"]
        check(isinstance(url, str) and 0 < len(url) <= 1024 and url.isascii() and url.isprintable()
              and not any(c in url for c in "\\ ?@<>"), "Expected a public HTTPS citation")
        parts = urlsplit(url)
        check(parts.scheme == "https" and len(parts.netloc) <= 253
              and re.fullmatch(r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}",
                               parts.netloc)
              and re.fullmatch(r"[a-zA-Z0-9_.:-]*", parts.fragment)
              and not parts.netloc.lower().endswith((".local", ".internal", ".localhost")),
              "Expected a public HTTPS citation")
        key = source["kind"], url
        check(key not in citations, "Duplicate citation")
        citations.add(key)
    check({"official", "price"} <= kinds and kinds.intersection({"benchmark", "community"}),
          "Include official model, price and measured results")


def trials(candidate, runs):
    efforts = set()
    for trial in rows(candidate["trials"], 16):
        fields(trial, "effort firstPass accepted retries workMicros retryMicros elapsedSeconds")
        effort = trial["effort"]
        if candidate["effortKey"]:
            identifier(effort)
        else:
            check(effort == "", "Effort without an option key")
        check(effort not in efforts, "Duplicate effort")
        efforts.add(effort)
        integer(trial["firstPass"], 0, runs)
        integer(trial["accepted"], trial["firstPass"], runs)
        integer(trial["retries"], trial["accepted"] - trial["firstPass"])
        integer(trial["workMicros"], 1, 10**15)
        integer(trial["retryMicros"], 0, 10**15)
        check(bool(trial["retries"]) == bool(trial["retryMicros"]), "Missing or inconsistent retry cost")
        check(not trial["retries"] or trial["firstPass"] < runs, "Nothing to retry")
        integer(trial["elapsedSeconds"], 1)


def ratings(candidate):
    efforts = set()
    for rating in rows(candidate["ratings"], 16):
        fields(rating, "effort score costMicros elapsedSeconds")
        effort = rating["effort"]
        if candidate["effortKey"]:
            identifier(effort)
        else:
            check(effort == "", "Effort without an option key")
        check(effort not in efforts, "Duplicate effort")
        efforts.add(effort)
        number(rating["score"], 0.0001, 10**9)
        integer(rating["costMicros"], 1, 10**15)
        integer(rating["elapsedSeconds"], 1)


def validate(evidence):
    fields(evidence, "schema asOf cases")
    integer(evidence["schema"], 1, 1)
    as_of = date_field(evidence["asOf"], today())
    cases = set()
    identities = {}
    for case in rows(evidence["cases"], len(ROLES) * len(PROBLEMS)):
        check(isinstance(case, dict), "Expected case object")
        kind = case.get("kind", "trials")
        check(isinstance(kind, str) and kind in CASE_KINDS, "Unknown evidence case kind")
        if kind == "leaderboard":
            allowed = {"kind", "role", "problem", "criteria", "harness", "minScore", "candidates", "unit"}
            required = allowed - {"unit"}
            check(required <= set(case) <= allowed, "Expected leaderboard case fields")
            if "unit" in case:
                label(case["unit"])
            number(case["minScore"], 0, 10**9)
        else:
            expected = "kind role problem criteria harness runs minAccepted candidates" if "kind" in case else (
                "role problem criteria harness runs minAccepted candidates"
            )
            fields(case, expected)
            integer(case["runs"], 1, 1000000)
            integer(case["minAccepted"], 1, case["runs"])
        role, problem = case["role"], case["problem"]
        check(isinstance(role, str) and role in ROLES and problem in PROBLEMS, "Unknown role or problem")
        check((role, problem) not in cases, "Duplicate role and problem")
        cases.add((role, problem))
        label(case["criteria"])
        label(case["harness"])
        routes = set()
        for item in rows(case["candidates"], 64):
            check(isinstance(item, dict), "Expected candidate object")
            if kind == "leaderboard":
                cand_allowed = {"provider", "model", "version", "family", "effortKey", "sources", "ratings", "provisional"}
                cand_req = cand_allowed - {"provisional"}
                check(cand_req <= set(item) <= cand_allowed, "Expected leaderboard candidate fields")
                if "provisional" in item:
                    check(type(item["provisional"]) is bool, "Invalid provisional flag")
            else:
                fields(item, "provider model version family effortKey sources trials")
            for key in ("provider", "model", "version", "family"):
                identifier(item[key], model=key in ("model", "version"))
            check(not re.search(r"(?:^|[-./])latest$", item["version"], re.I), "Expected an exact version")
            check(item["effortKey"] in ("", *OPTIONS), "Unknown effort option")
            route = item["provider"], item["model"]
            check(route not in routes, "Duplicate route")
            routes.add(route)
            identity = item["version"], item["family"], item["effortKey"]
            check(identities.setdefault(route, identity) == identity, "Inconsistent model identity")
            sources(item["sources"], as_of)
            if kind == "leaderboard":
                ratings(item)
            else:
                trials(item, case["runs"])
    return evidence
