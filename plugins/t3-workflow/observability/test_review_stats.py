"""Synthetic independent reviews. No repository, account or profile data."""
from pathlib import Path
import ast
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from observability.review_stats import summarize


def review(*entries, number=1, slots="abc", completed=None, status="completed",
           purpose="initial-full", case="case", scope="standalone", risk="high"):
    common = dict(case=case, scope=scope, round=str(number), at=number * 100)
    observations = [dict(kind="cr_start", purpose=purpose, base="0", head="1", risk=risk,
                         slots=list(slots))]
    for slot in completed if completed is not None else slots:
        observations.append(dict(kind="cr_slot", slot=slot, provider="p", model=slot,
                                 effort="high", attempt=1, status="completed"))
    observations.extend(entries)
    observations.append(dict(kind="cr_end", status=status, at=common["at"] + 30, closed_ms=common["at"] + 30,
                             findings=sum(e["kind"] == "cr_finding" for e in entries)))
    return [dict(common, **event) for event in observations]


def finding(slot, root="C1", severity="P1", outcome="confirmed", **kw):
    return dict(kind="cr_finding", slot=slot, finding=root, severity=severity,
                outcome=outcome, evidence="static", **kw)


def model(result, label):
    return next(m for m in result["models"] if m["model"] == label)


class ReviewStats(unittest.TestCase):
    def test_no_rounds_no_inferred_cost_or_verdict(self):
        data = summarize([])
        self.assertEqual(data["models"], [])
        self.assertEqual(data["coverage"]["rounds"], 0)
        for metric in ("cost_micros", "known_misses", "round_wall_ms", "false_positive_rate"):
            self.assertIsNone(data["team"][metric])

    def test_replayed_checkpoint_and_interrupted_attempt(self):
        events = review(slots="a", scope="bound", purpose="standard")
        events[0]["timed"] = False
        events[1].update(attempt=2, elapsed_ms=17)
        events.extend([dict(events[1], status=status, attempt=1, elapsed_ms=8)
                       for status in ("claimed", "interrupted")])
        data = summarize([events])
        self.assertEqual(data["team"]["measured_usage"]["elapsed_ms"], 25)
        self.assertIn("checkpoint_only", data["team"]["cost_gaps"])
        self.assertIsNone(data["team"]["elapsed_ms_per_case"])
        self.assertEqual(model(data, "a")["interrupted_attempts"], 1)
        self.assertIsNone(data["team"]["round_wall_ms"])
        self.assertEqual(data["team"]["completed"], 1)

    def test_shared_hits_and_omission_are_not_duplicate_penalties(self):
        events = review(finding("b"), finding("c"), finding("c"), finding("a", "C2", "P0"))
        data = summarize([events])
        self.assertEqual(data, summarize([events[::-1]]))
        team = data["team"]
        self.assertEqual((team["p0"], team["p1"]), (1, 1))
        self.assertEqual(team["omitted_shared_p0_p1"], 1)
        self.assertEqual(team["shared_p0_p1"], 1)
        self.assertEqual(team["unique_p0_p1"], 1)
        for name in "bc":
            route = model(data, name)
            self.assertEqual((route["p1"], route["unique_p0_p1"], route["peer_misses"]), (1, 0, 1))
            self.assertEqual(route["false_positive_rate"], 0)
        self.assertEqual(model(data, "a")["peer_misses"], 1)
        other = summarize([review(*[finding(key) for key in "abc"])])
        self.assertEqual([r["p1"] for r in other["models"]], [1, 1, 1])
        self.assertEqual(other["team"]["p1"], 1)

    def test_missing_report_no_exclusivity_and_no_invented_clean(self):
        data = summarize([review(finding("a"), completed="ab", status="partial")])
        self.assertEqual(model(data, "a")["uncertain_unique_p0_p1"], 1)
        self.assertEqual(model(data, "a")["unique_p0_p1"], 0)
        self.assertEqual(model(data, "b")["zero_findings"], 1)
        self.assertIsNone(model(data, "b")["false_positive_rate"])
        self.assertEqual(data["coverage"]["missing_slots"], 1)
        truncated = review()
        truncated[-1]["findings"] = 1
        result = summarize([truncated, review()[:-1], [], review(status="cancelled")])
        self.assertEqual(result["coverage"]["unknown_results"], 3)
        self.assertEqual(result["coverage"]["unmatched_rounds"], 1)
        self.assertEqual(result["team"]["zero_findings"], 0)
        self.assertIsNone(result["team"]["round_wall_ms"])

    def test_repeated_cause_and_final_downgrade_survive_out_of_order_arrival(self):
        original = review(finding("a"), finding("b"), finding("a", "C2", "P2"))
        revised = review(finding("c"), finding("c", "C3", reopened=True),
                         dict(kind="cr_revision", finding="C1", revision=2,
                              severity="P2", outcome="confirmed"),
                         dict(kind="cr_revision", finding="C1", revision=1,
                              severity="P0", outcome="confirmed"),
                         number=2, purpose="incremental")
        result = summarize([revised, original])
        self.assertEqual(result["team"]["p1"], 0)
        self.assertEqual(result["team"]["p2"], 2)
        self.assertEqual(result["team"]["rechecks"], 2)
        self.assertEqual(result["team"]["downgraded"], 1)
        self.assertEqual(result["team"]["original_severity"]["P1"], 1)
        self.assertEqual(len(result["models"]), 6)
        self.assertEqual(result, summarize([original, revised]))

    def test_lost_receipt_does_not_turn_a_known_cause_into_a_new_hit(self):
        partial = review(finding("a"))[:-1]
        result = summarize([partial, review(finding("b"), number=2)])
        self.assertEqual(result["coverage"]["unknown_results"], 1)
        self.assertEqual(result["team"]["p1"], 0)
        self.assertEqual(model(result, "b")["rechecks"], 1)

    def test_persisted_misses_are_separate_from_peer_misses(self):
        miss = dict(kind="cr_miss", finding="C1", severity="P1", revision=1,
                    status="confirmed", source="feedback")
        clean = summarize([review()])
        self.assertIsNone(clean["team"]["known_misses"])
        result = summarize([review(miss)])
        self.assertEqual(result["team"]["known_misses"], 1)
        self.assertEqual(result["team"]["missed_p1"], 1)
        self.assertEqual(model(result, "a")["known_misses"], 1)
        self.assertEqual(model(result, "a")["peer_misses"], 0)
        self.assertEqual(summarize([review(finding("b"), miss)])["coverage"]["unverifiable_misses"], 1)
        self.assertEqual(summarize([review(miss, completed="a")])["coverage"]["unverifiable_misses"], 1)
        result = summarize([review(miss, dict(miss, revision=2, status="withdrawn"))])
        self.assertIsNone(result["team"]["known_misses"])
        self.assertEqual(result["coverage"]["withdrawn_misses"], 1)
        result = summarize([review(finding("a")), review(miss, number=2, purpose="incremental")])
        self.assertEqual(result["coverage"]["unverifiable_misses"], 1)
        result = summarize([review(finding("a"), number=2, purpose="incremental"), review(miss)])
        self.assertEqual(result["team"]["known_misses"], 1)
        self.assertEqual(result["team"]["p1"], 1)

    def test_anonymous_report_preserves_team_coverage(self):
        events = review(finding("a"), finding("private-slot"), slots=["a", "private-slot"])
        events[2].update(provider="", model="")
        result = summarize([events])
        self.assertEqual(result["coverage"]["unknown_models"], 1)
        self.assertEqual(result["coverage"]["complete_rounds"], 1)
        self.assertEqual(result["team"]["p1"], 1)
        self.assertEqual(model(result, "a")["shared_p0_p1"], 1)
        self.assertEqual(len(result["models"]), 1)
        self.assertEqual(result["omitted_groups"], 0)
        self.assertNotIn("private-slot", json.dumps(result))

    def test_explicit_acceptance_is_distinct_from_a_decision_label(self):
        result = summarize([review(finding("a", outcome="decision"),
                                   finding("b", "C2", outcome="decision"),
                                   dict(kind="cr_impact", finding="C1", action="accept_risk",
                                        evidence="static"))])
        self.assertEqual(model(result, "a")["impacts"], {"accept_risk": 1})
        self.assertEqual(model(result, "b")["impacts"], {})
        self.assertEqual(result["team"]["adjudicated"], 0)

    def test_adjudication_impact_and_evidence(self):
        action = dict(kind="cr_impact", finding="C1", action="fix", evidence="test")
        events = review(finding("a", original_severity="P0"), finding("b"),
                        finding("a", "C2", outcome="false_positive"),
                        finding("a", "C3", outcome="pending"),
                        finding("a", "C4", outcome="excluded"),
                        finding("a", "C5", outcome="decision"),
                        action, action, dict(action, finding="C2", action="block"))
        result = summarize([events])
        self.assertEqual(result["team"]["impacts"], {"fix": 1})
        self.assertEqual(result["team"]["impact_evidence"], {"test": 1})
        route = model(result, "a")
        self.assertEqual(route["impacts"], {"fix": 1})
        self.assertEqual(route["downgraded"], 1)
        self.assertEqual(route["adjudicated"], 2)
        self.assertEqual(route["false_positive_rate"], .5)
        self.assertEqual(route["evidence"], {"static": 5})
        self.assertEqual(route["pending"], 1)
        self.assertEqual(route["decision"], 1)
        self.assertEqual(route["excluded"], 1)

    def test_attempts_are_charged_once_with_failed_attempts_and_no_partial_totals(self):
        events = review(finding("a"), slots="a", scope="bound")
        receipt = events[1]
        receipt.update(attempt=2, verified=True, version="v" * 64, cost_micros=20,
                       elapsed_ms=10, tokens=20)
        events += [dict(receipt, status="claimed", verified=False),
                   dict(receipt, status="failed", attempt=1, elapsed_ms=2, cost_micros=5)]
        outcome = summarize([events])
        group = model(outcome, "a")
        self.assertTrue(group["verified"])
        self.assertEqual(group["version"], "v" * 16)
        self.assertEqual(group["attempts"], 2)
        self.assertEqual(group["completed"], 1)
        self.assertEqual(group["cost_micros_per_case"], 25)
        self.assertEqual(group["cost_micros_per_severe"], 25)
        self.assertEqual(group["elapsed_ms"], 12)
        self.assertEqual(group["tokens"], 40)
        self.assertEqual(outcome["team"]["round_wall_ms"], 30)
        del events[-1]["cost_micros"]
        self.assertIsNone(summarize([events])["team"]["cost_micros"])

    def test_cost_requires_intact_results_and_contiguous_attempts(self):
        good = review(finding("a"), slots="a")
        good[1]["tokens"] = 20
        bad = review(case="other", slots="a", status="cancelled")
        bad[1]["tokens"] = 50
        for other in (bad, bad[:-1]):
            result = summarize([good, other])
            for group in (result["team"], model(result, "a")):
                self.assertEqual(group["measured_usage"]["tokens"], 70)
                self.assertIsNone(group["tokens_per_case"])
                self.assertIsNone(group["tokens_per_severe"])
        good[1].update(attempt=2, verified=True)
        missing = summarize([good])
        self.assertIsNone(missing["team"]["tokens"])
        self.assertIn("missing_attempt", model(missing, "a")["cost_gaps"])
        good.append(dict(good[1], attempt=1, verified=False, status="interrupted", tokens=None))
        retry = summarize([good])
        verified, = [m for m in retry["models"] if m["verified"]]
        self.assertIn("split_retry", verified["cost_gaps"])
        self.assertIsNone(verified["tokens_per_severe"])
        self.assertIsNone(retry["team"]["tokens"])
        good.append(dict(good[1], status="failed"))
        ambiguous = summarize([good])
        self.assertEqual(ambiguous["coverage"]["ambiguous_attempts"], 1)
        self.assertEqual(ambiguous["team"]["measured_usage"], {})

    def test_missing_start_does_not_hide_model_cost_gap(self):
        good = review(finding("a"), slots="ab")
        good[1].update(tokens=100, verified=True, version="v1")
        good[2].update(tokens=50)
        lost = review(slots="a", case="other")[1:]
        lost[0].update(tokens=900)
        lost.append(dict(lost[0], status="dispatched"))
        for rounds in ([good, lost], [lost, good]):
            result = summarize(rounds)
            self.assertEqual(result["team"]["measured_usage"]["tokens"], 1050)
            self.assertIsNone(result["team"]["tokens_per_case"])
            affected = model(result, "a")
            self.assertIn("missing_start", affected["cost_gaps"])
            self.assertIsNone(affected["tokens_per_case"])
            self.assertIsNone(affected["tokens_per_severe"])
            self.assertEqual(affected["completed"], 1)
            self.assertEqual(model(result, "b")["tokens_per_case"], 50)
        good[1]["effort"] = ""
        self.assertIsNone(model(summarize([lost, good]), "a")["tokens_per_case"])

    def test_missing_start_requires_comparable_effort_evidence(self):
        good = review(finding("a"), slots="a")
        good[1].update(tokens=100, effort="low")
        lost = review(slots="a", case="other")[1:2]
        lost[0].update(status="dispatched", effort="high")
        for verified, other_verified in ((True, False), (False, True), (True, True), (False, False)):
            with self.subTest(verified=verified, other_verified=other_verified):
                good[1]["verified"] = verified
                lost[0]["verified"] = other_verified
                group = model(summarize([lost, good]), "a")
                expected = 100 if verified == other_verified else None
                self.assertEqual(group["tokens_per_case"], expected)
                self.assertEqual(group["tokens_per_severe"], expected)
                self.assertEqual(group["measured_usage"]["tokens"], 100)
        lost[0]["scope"] = "bound"
        good[1]["verified"] = True
        self.assertEqual(model(summarize([lost, good]), "a")["tokens_per_case"], 100)

    def test_cost_accounting_has_one_entry_for_attempts_and_ratios(self):
        tree = ast.parse(Path(__file__).with_name("review_stats.py").read_text())
        charges, ratios, matching = [], set(), set()
        for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "attempt":
                    charges.append((function.name, node.func.value.id))
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "could_match":
                    matching.add(function.name)
                if isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "cost_gaps", "do not mutate individual cost buckets")
                if isinstance(node, ast.Constant) and node.value in ("_per_case", "_per_severe"):
                    ratios.add(function.name)
        self.assertCountEqual(charges, [("_account", "team"), ("_account", "target")])
        self.assertEqual(matching, {"result"})
        self.assertEqual(ratios, {"_costs"})

    def test_attempt_loss_matrix_and_unrelated_groups(self):
        good = review(finding("a"), slots="a")
        good[1].update(tokens=100, effort="low", verified=True)
        start, slot, end = review(slots="a", case="other")
        usage = dict(slot, kind="cr_usage", tokens=900, effort="low")
        del usage["status"]
        variants = {
            "ambiguous terminal": [start, slot, dict(slot, status="failed"), end],
            "ambiguous terminal with usage": [start, slot, dict(slot, status="failed"), usage, end],
            "ambiguous route with usage": [start, slot, dict(slot, model="b"), usage, end],
            "ambiguous model": [start, slot, dict(slot, model="b"), end],
            "undeclared slot": [dict(start, slots=["b"]), slot, end],
            "missing slot": [start, end],
            "anonymous": [dict(slot, model="", provider="")],
            "missing start and slot": [end],
            "cancelled": [start, dict(slot, status="failed"), dict(end, status="cancelled")],
            "missing attempt": [start, dict(slot, attempt=2), end],
            "split retry": [start, dict(slot, status="failed"), dict(slot, attempt=2, model="b"), end],
            "orphan usage": [start, usage, end],
            "usage only": [usage],
        }
        for name, events in variants.items():
            with self.subTest(name=name):
                data = summarize([good, events])
                self.assertEqual(data, summarize([events[::-1], good]))
                verified, = [m for m in data["models"] if m["verified"]]
                for group in (data["team"], verified, data["including_rework"]):
                    self.assertIsNone(group["tokens_per_case"])
                    self.assertIsNone(group["tokens_per_severe"])
                self.assertTrue(verified["cost_gaps"])
                if usage in events:
                    self.assertEqual(data["team"]["measured_usage"]["tokens"], 1000)
                    self.assertEqual(verified["measured_usage"]["tokens"], 100)
                unrelated = [dict(e, scope="bound") for e in events]
                control, = [m for m in summarize([good, unrelated])["models"] if m["verified"]]
                self.assertEqual(control["tokens_per_case"], 100)
        for other in ([dict(start, risk="low"), end], [dict(start, purpose="full"), end],
                      [start, dict(slot, model="b", status="failed"), end]):
            self.assertEqual(model(summarize([good, other]), "a")["tokens_per_case"], 100)

    def test_zero_valid_slots_do_not_establish_a_timed_review(self):
        start, slot, end = review(slots="a")
        for rows in ([start, end], [start, slot, dict(slot, status="failed"), end]):
            data = summarize([rows])
            self.assertEqual(data["coverage"]["unknown_results"], 1)
            self.assertIsNone(data["team"]["round_wall_ms"])

    def test_independent_slots_with_identical_model(self):
        for both in (True, False):
            hits = [finding("b")] + ([finding("a")] if both else [])
            events = review(*hits, slots="ab")
            events[2]["model"] = "a"
            result = summarize([events])
            group, = result["models"]
            self.assertEqual((group["completed"], group["zero_findings"]), (2, int(not both)))
            self.assertEqual((group["p1"], group["peer_misses"]), (1, int(not both)))
            self.assertEqual(group["shared_p0_p1"], int(both))
            self.assertEqual(group["unique_p0_p1"], int(not both))
            self.assertEqual(result["team"].get("omitted_unique_p0_p1", 0), int(not both))

    def test_dismissed_reopen_remains_adjudicated(self):
        result = summarize([review(finding("a", "U1", outcome="false_positive", reopened=True))])
        self.assertEqual(model(result, "a")["false_positive_rate"], 1)

    def test_separate_cases_and_versions_do_not_leak(self):
        a = review(finding("a"), case="first-secret", slots="a")
        b = review(finding("a"), case="second-secret", slots="a")
        b[1].update(effort="xhigh")
        c = review(case="third-secret", scope="bound", slots="a")
        d = review(case="fourth-secret", risk="low", slots="a")
        data = summarize([a, b, c, d])
        self.assertEqual(len(data["models"]), 4)
        self.assertEqual(data["team"]["p1"], 2)
        self.assertNotIn("secret", json.dumps(data))
