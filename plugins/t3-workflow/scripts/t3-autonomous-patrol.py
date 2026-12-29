#!/usr/bin/env python3
"""Check and settle the hourly patrol of a grouped autonomous session. Started by t3-autonomous-state.sh."""
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(argv=None):
    from autonomous import patrol
    print(json.dumps(patrol.run(sys.argv[1:] if argv is None else argv), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
