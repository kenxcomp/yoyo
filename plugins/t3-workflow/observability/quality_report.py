"""Task-local attribution, then cross-task aggregation of observed quality evidence."""
from collections import Counter, defaultdict

TIERS = ("direct", "standard", "deep", "critical")
GROUP_LIMIT = 40


def contributions(events, omissions):
    """A corroborating duplicate rules out exclusive credit, regardless of arrival order."""
    reporters = defaultdict(set)
    confirmed = {}
    scores = defaultdict(Counter)
    exclusive = Counter(omitted_unique_confirmed=0, omitted_unique_p0_p1=0,
                        omitted_shared_confirmed=0, omitted_shared_p0_p1=0)
    counts = Counter(confirmed=0, confirmed_classes=0, unique_confirmed=0, unique_p0_p1=0,
                     shared_confirmed=0, duplicate=0, false_positive=0, decision=0)
    for event in events:
        if event["kind"] != "finding":
            continue
        reviewer, outcome, finding = event["reviewer"], event["outcome"], event["finding"]
        scores[reviewer][outcome] += 1
        counts[outcome] += 1
        if outcome in ("duplicate", "confirmed"):
            reporters[finding].add(reviewer)
        if outcome == "confirmed":
            # P0 is highest. Multiple confirmed reports still name a single class.
            confirmed[finding] = min(confirmed.get(finding, "P3"), event["severity"])
    for finding, severity in confirmed.items():
        counts["confirmed_classes"] += 1
        if reporters[finding] <= omissions:
            label = "omitted_unique" if len(reporters[finding]) == 1 else "omitted_shared"
            exclusive[label + "_confirmed"] += 1
            exclusive[label + "_p0_p1"] += severity in ("P0", "P1")
        if len(reporters[finding]) != 1:
            counts["shared_confirmed"] += 1
            continue
        reviewer, = reporters[finding]
        for counter in (scores[reviewer], counts):
            counter["unique_confirmed"] += 1
            counter["unique_p0_p1"] += severity in ("P0", "P1")
            counter["unique_" + severity.lower()] += 1
    return counts, scores, exclusive


def ranked(groups, render, priority):
    ordered = sorted(groups.items(), key=lambda pair: (-pair[1][priority], -pair[1]["tasks"], str(pair[0])))
    return dict(groups=[render(key, values) for key, values in ordered[:GROUP_LIMIT]],
                omitted_groups=max(0, len(ordered) - GROUP_LIMIT))


class QualityReport:
    def __init__(self):
        self.coverage = Counter(tasks=0, with_quality=0, with_feedback=0, delivered_with_feedback=0,
                                with_policy=0, ambiguous_policy=0, incomplete_policy_tasks=0, with_findings=0,
                                delivered_without_feedback=0, feedback_without_gate=0, tasks_without_feedback=0)
        self.events = Counter()
        self.stages = defaultdict(Counter)
        self.findings = Counter()
        self.outcomes = {kind: Counter() for kind in ("test", "rework", "feedback")}
        self.test_gate = Counter(blocked=0, overrides=0, full_runs=0, full_failed=0, full_duration_ms=0)
        self.failure_causes = Counter()
        self.feedback_tasks = Counter()
        self.reviewers = defaultdict(Counter)
        self.omitted = defaultdict(Counter)
        self.comparisons = defaultdict(Counter)
        self.shadow = Counter(compared=0, lower=0, same=0, higher=0, unknown_omissions=0,
                              unmatched_reports=0, with_omitted_reports=0, without_omitted_reports=0,
                              partial_omitted_reports=0, omitted_unique_confirmed=0, omitted_unique_p0_p1=0,
                              omitted_shared_confirmed=0, omitted_shared_p0_p1=0,
                              derived=0, derived_with_order=0)
        self.derived_floors = Counter()

    def add(self, rows, delivered, status=None):
        events = [row["data"] for row in rows if row["kind"] == "quality"]
        self.coverage["tasks"] += 1
        # Counted for every task: silence stays unknown, with and without quality evidence.
        reported = any(event["kind"] == "feedback" for event in events)
        self.coverage["tasks_without_feedback"] += not reported
        self.coverage["delivered_without_feedback"] += delivered and not reported
        self.coverage["feedback_without_gate"] += reported and not delivered
        if not events:
            return
        self.coverage["with_quality"] += 1
        policies = []
        feedback = set()
        for event in events:
            kind = event["kind"]
            self.events[kind] += 1
            label = kind + "/" + event["outcome"] if "outcome" in event else kind
            self.stages[str(event.get("stage", "unknown"))][label] += 1
            if kind == "policy":
                policies.append(event)
            if kind in self.outcomes:
                self.outcomes[kind][event["outcome"]] += 1
            if kind == "test":
                if event["outcome"] == "blocked":
                    self.test_gate["blocked"] += 1
                elif event["outcome"] == "override":
                    self.test_gate["overrides"] += 1
                elif event["outcome"] == "diagnosed":
                    if event.get("failure_cause"):
                        self.failure_causes[event["failure_cause"]] += 1
                else:
                    if event.get("scope") in ("task-full", "repo-wide"):
                        if event["outcome"] in ("ran", "failed"):
                            self.test_gate["full_runs"] += 1
                        if event["outcome"] == "failed":
                            self.test_gate["full_failed"] += 1
                        if isinstance(event.get("duration_ms"), int):
                            self.test_gate["full_duration_ms"] += event["duration_ms"]
                    if event.get("failure_cause"):
                        self.failure_causes[event["failure_cause"]] += 1
            if kind == "feedback":
                feedback.add(event["outcome"])
        self.feedback_tasks.update(feedback)
        self.coverage["with_feedback"] += bool(feedback)
        self.coverage["delivered_with_feedback"] += bool(feedback) and delivered
        omissions = set(policies[0].get("omitted_reviewers", [])) if len(policies) == 1 else set()
        counts, scores, exclusive = contributions(events, omissions)
        self.coverage["with_findings"] += bool(scores)
        self.findings.update(counts)
        for reviewer, values in scores.items():
            self.reviewers[reviewer].update(values)
            self.reviewers[reviewer]["tasks"] += 1

        self.coverage["with_policy"] += bool(policies)
        if len(policies) != 1:
            self.coverage["ambiguous_policy"] += len(policies) > 1
            return
        if status and (status["malformed"] or status["interrupted"]):
            self.coverage["incomplete_policy_tasks"] += 1
            return
        policy = policies[0]
        actual, recommended = policy["actual"], policy["recommended"]
        if policy.get("assessment_source") == "derived":
            # The validator guarantees a frozen order. A floor is never compared as a recommendation.
            self.shadow.update(derived=1, derived_with_order=1)
            self.derived_floors[actual + "->" + recommended] += 1
            return
        risk = policy.get("risk", policy.get("assessment", {}).get("impact", "unknown"))
        key = (policy["policy_version"], risk, actual, recommended)
        group = self.comparisons[key]
        group["tasks"] += 1
        group["with_findings"] += bool(scores)
        group["with_feedback"] += bool(feedback)
        group.update("feedback_" + outcome for outcome in feedback)
        self.shadow["compared"] += 1
        diff = TIERS.index(recommended) - TIERS.index(actual)
        self.shadow["lower" if diff < 0 else "higher" if diff > 0 else "same"] += 1
        if "omitted_reviewers" not in policy:
            self.shadow["unknown_omissions"] += 1
            return
        if "reviewers" in policy and set(scores) - set(policy["reviewers"]):
            self.shadow["unmatched_reports"] += 1
            group["unmatched_reports"] += 1
            return
        if omissions:
            observed = omissions.intersection(scores)
            sample = "with_omitted_reports" if observed else "without_omitted_reports"
            self.shadow[sample] += 1
            group[sample] += 1
            if observed and observed != omissions:
                self.shadow["partial_omitted_reports"] += 1
                group["partial_omitted_reports"] += 1
            if observed:
                self.shadow.update(exclusive)
                group.update(exclusive)
        for reviewer in omissions:
            values = scores.get(reviewer, Counter())
            omitted = self.omitted[reviewer]
            omitted["tasks"] += 1
            omitted["with_findings"] += bool(values)
            omitted.update(values)

    def result(self, *, by_stage=False):
        def reviewer(key, values):
            default = None if values.get("with_findings") == 0 else 0
            return dict({"reviewer": key[:16], "unique_confirmed": default, "unique_p0_p1": default}, **values)

        def comparison(key, values):
            return dict(policy_version=key[0], risk=key[1], actual=key[2], recommended=key[3], **values)

        details = {"by_stage": dict(self.stages)} if by_stage else {}
        shadow = dict(self.shadow)
        if not shadow["with_omitted_reports"]:
            for key in shadow:
                if key.startswith("omitted_"):
                    shadow[key] = None
        return dict(coverage=self.coverage, events=self.events, findings=self.findings, **details,
                    reviewers=ranked(self.reviewers, reviewer, "unique_p0_p1"),
                    feedback_tasks=self.feedback_tasks, **self.outcomes,
                    test_gate=dict(self.test_gate, failure_causes=dict(self.failure_causes)),
                    shadow=dict(shadow, derived_floors=self.derived_floors,
                                comparisons=ranked(self.comparisons, comparison, "omitted_unique_p0_p1"),
                                omitted_reviewers=ranked(self.omitted, reviewer, "unique_p0_p1")))
