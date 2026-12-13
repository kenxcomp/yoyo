import json
import unittest
from fixtures import CASES, fill, templates
from replay import HERE, Trace, contracts, snapshot, suite
from roles import planning, review_rounds


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = json.loads((HERE / "baseline.json").read_text())
        cls.plan = planning(False)
        cls.rounds = review_rounds(False)
        cls.results = suite("message", [], cls.plan, cls.rounds)

    def test_replay_deterministic(self):
        self.assertEqual(self.results, suite("message", [], self.plan, self.rounds))
        self.assertEqual(set(snapshot(self.results)), set(self.baseline))
        self.assertEqual(self.results["provider_usage"], "unknown")
        for name, row in snapshot(self.results).items():
            self.assertEqual(row["gate"], self.baseline[name]["gate"])
            if "B2" in row["generated"]:
                self.assertLess(row["bytes"], self.baseline[name]["bytes"], name)
                prior = self.baseline[name]["generated"]
                self.assertLessEqual(sum(row["generated"][k] for k in ("B2", "B3")),
                                     (prior["B2"] + prior["B3"]) / 2)

    def test_branch_and_round_counts(self):
        tasks = self.results["tasks"]
        self.assertEqual(set(tasks["A"]["generated_bytes"]), {"B1"})
        self.assertIn("approval", tasks["D"]["generated_bytes"])
        self.assertIn("1/judge", tasks["C-pr"]["by_stage_role"])
        self.assertIn("2/red", tasks["C-pr"]["by_stage_role"])
        self.assertNotIn("1/judge", tasks["B-pr"]["by_stage_role"])
        self.assertEqual(tasks["B-local"]["by_stage_role"]["3/reviewer"]["events"], 5 * 3)
        # Coordinator, three HOSTs and five CR slots. C adds seven planning
        # slots and two TDD delegates, D resumes a new run for approval.
        self.assertEqual(tasks["B-local"]["coverage"]["runs"], 9)
        self.assertEqual(tasks["C-local"]["coverage"]["runs"], 18)
        self.assertEqual(tasks["D"]["coverage"]["runs"], 10)
        self.assertEqual(self.plan[1][4]["product_decisions"], [])
        historical = templates()
        for case in CASES:
            for old in historical:
                self.assertNotIn("<TARGET_BRANCH>", fill(old, case))

    def test_no_missing_extra_reads_or_schema(self):
        msg = self.results["tasks"]["B-pr"]
        output = suite("output", [], self.plan, self.rounds)["tasks"]["B-pr"]
        self.assertGreater(output["by_kind"]["schema"], 0)
        self.assertGreater(output["bytes"], msg["bytes"])
        self.assertGreater(msg["by_kind"]["script"], 0)
        self.assertGreater(msg["by_kind"]["read"], 0)
        self.assertFalse(msg["usage"]["actual"])

    def test_interrupted_concurrent_tasks(self):
        first, other = (self.results["tasks"][task] for task in ["E1", "E2"])
        self.assertEqual((first["recoveries"], first["retries"], first["invalid_receipts"]), (1, 1, 1))
        self.assertEqual(first["failed_events"], 1)
        self.assertLess(self.results["parallel_wall_ms"], first["wall_ms"] + other["wall_ms"])
        self.assertEqual(other["recoveries"], 0)

    def test_retry_counts_preparation_and_output_schema_twice(self):
        trace = Trace(next(case for case in CASES if case.recover))
        trace.stage = 2
        trace.stage_card("output", [], False)
        schemas = [r["bytes"] for r in trace.rows if r["kind"] == "schema"]
        self.assertEqual(schemas, [len(contracts.encode(contracts.schema("event")).encode())] * 2)
        prepares = [r["bytes"] for r in trace.rows
                    if r["kind"] == "script" and r["role"] == "coordinator" and r["bytes"] > schemas[0]]
        self.assertEqual(len(prepares), 2)
        self.assertEqual(prepares[0], prepares[1])
