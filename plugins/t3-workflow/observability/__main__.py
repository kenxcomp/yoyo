"""Run from the plugin directory with python3 -B -m observability."""
import argparse
import json
import sys

from .report import summarize
from .store import decode, load, record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["import", "report", "clear"])
    parser.add_argument("--project", required=True)
    parser.add_argument("--coordinator", required=True)
    parser.add_argument("--task", required=True)
    args = parser.parse_args()
    scope = dict(project=args.project, coordinator=args.coordinator, task=args.task)
    if args.action == "import":
        accepted = rejected = 0
        for line in sys.stdin.buffer:
            try:
                data = decode(line)
                if (not isinstance(data, dict) or data.get("kind") != "usage" or "payload" in data
                        or not record(**scope, **data)):
                    rejected += 1
                else:
                    accepted += 1
            except (TypeError, ValueError, RecursionError):
                rejected += 1
        print(json.dumps(dict(accepted=accepted, rejected=rejected)))
        return int(rejected > 0)
    try:
        rows, status = load(**scope, clear=args.action == "clear")
    except (OSError, ValueError):
        parser.error("check the private task directory and observation integrity")
    if args.action == "report":
        result = dict(summarize(rows), storage=status)
        if any(row["kind"] == "quality" for row in rows):
            from .quality_report import QualityReport
            quality = QualityReport()
            quality.add(rows, result["final_gate"] == "ok", status)
            result["quality"] = quality.result()
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
