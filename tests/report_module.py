"""Not a test: a small program for test_refresh_process.py, run with `python -m tests.report_module`."""

import json
import sys

print("some output before the report")
print("a warning", file=sys.stderr)
print(json.dumps({"fixtures": 3, "predicted": {"reg": 74}}))
