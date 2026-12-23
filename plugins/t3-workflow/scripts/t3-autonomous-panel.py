#!/usr/bin/env python3
"""Contract placeholder: refuse until the implementation is installed (references/standing-rules.md)."""
import json
import sys

print(json.dumps({"ok": False, "matched": False, "reason": "not active"}))
sys.exit(1)
