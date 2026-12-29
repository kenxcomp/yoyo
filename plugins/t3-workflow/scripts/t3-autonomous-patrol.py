#!/usr/bin/env python3
"""Check and settle the hourly patrol of a grouped autonomous session. Started by t3-autonomous-state.sh."""
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(argv=None):
    from autonomous import hints, patrol
    from autonomous.session import DAMAGED
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["pointer"]:
            for line in hints.pointer(argv[1:]):
                print(line)
            return 0
        answer = patrol.run(argv)
    except DAMAGED as exc:
        print("t3-autonomous-patrol: " + " ".join(str(exc).split()), file=sys.stderr)
        return 2
    print(json.dumps(answer, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
