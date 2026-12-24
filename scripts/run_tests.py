r"""Runs the test suite in parts at the same time; each part is its own pytest with its own test database.

    .venv\Scripts\python scripts\run_tests.py              every test
    .venv\Scripts\python scripts\run_tests.py --parts 2    fewer parts at once (a busy laptop)
    .venv\Scripts\python scripts\run_tests.py tests\test_flows.py tests\test_slips.py

Most of the suite's time is waiting for the database, so parts side by side finish in a fraction of the time. Files are
shared out by how long each took last time (.pytest_cache/file_seconds.json). In a git worktree without a .env of its
own, the main folder's database address is used: without it every database test would be skipped.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECONDS = ROOT / ".pytest_cache" / "file_seconds.json"


def environment() -> dict[str, str]:
    env = dict(os.environ)
    if (ROOT / ".env").exists():
        return env
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    main_env = Path(common).parent / ".env" if common else None
    if main_env and main_env.exists():
        for line in main_env.read_text(encoding="utf-8").splitlines():
            if found := re.match(r"(SPORTSANALYZER_\w+)=(.*)", line.strip()):
                env.setdefault(found[1], found[2].strip().strip("\"'"))
    return env


def last_times() -> dict[str, float]:
    return json.loads(SECONDS.read_text(encoding="utf-8")) if SECONDS.exists() else {}


def share_out(files: list[str], parts: int, known: dict[str, float]) -> list[list[str]]:
    """Longest file first, each to the part with the least work so far. A file never timed counts as an average one."""
    average = sum(known.values()) / len(known) if known else 1.0
    groups: list[list[str]] = [[] for _ in range(parts)]
    load = [0.0] * parts
    for file in sorted(files, key=lambda f: -known.get(f, average)):
        least = load.index(min(load))
        groups[least].append(file)
        load[least] += known.get(file, average)
    return [g for g in groups if g]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the tests in parts at the same time")
    parser.add_argument("files", nargs="*", help="test files (default: all of them)")
    # A third of the processor threads: the model tests use several each, and the app keeps running beside this.
    parser.add_argument("--parts", type=int, default=max(1, (os.cpu_count() or 1) // 3))
    args = parser.parse_args()
    files = [Path(f).as_posix() for f in args.files] or sorted(f"tests/{p.name}" for p in (ROOT / "tests").glob("test_*.py"))
    started, env = time.monotonic(), environment()
    known, failed = last_times(), False
    with tempfile.TemporaryDirectory() as folder:
        running = []
        for number, group in enumerate(share_out(files, max(1, args.parts), known), start=1):
            report, output = Path(folder, f"{number}.xml"), Path(folder, f"{number}.txt")
            command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *group]
            with output.open("w", encoding="utf-8") as sink:
                process = subprocess.Popen(command, cwd=ROOT, stdout=sink, stderr=subprocess.STDOUT,
                                           env={**env, "SA_TEST_PART": str(number), "PYTHONIOENCODING": "utf-8"})
            running.append((number, group, process, report, output))
        counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
        for number, group, process, report, output in running:
            code = process.wait()
            text = output.read_text(encoding="utf-8", errors="replace")
            print(f"part {number} ({len(group)} files): {text.strip().splitlines()[-1] if text.strip() else 'no output'}")
            if code:
                failed = True
                print(text)
            if not report.exists():
                continue
            suite = ET.parse(report).getroot().find("testsuite")
            for key in counts:
                counts[key] += int(suite.get(key, 0))
            taken: dict[str, float] = {}
            for case in suite.iter("testcase"):
                if module := re.match(r"tests\.(\w+)", case.get("classname", "")):
                    file = f"tests/{module[1]}.py"
                    taken[file] = taken.get(file, 0.0) + float(case.get("time", 0))
            known.update({k: round(v, 1) for k, v in taken.items()})
    SECONDS.parent.mkdir(exist_ok=True)
    SECONDS.write_text(json.dumps(known, indent=1, sort_keys=True), encoding="utf-8")
    bad = counts["failures"] + counts["errors"]
    print(f"{counts['tests'] - bad - counts['skipped']} passed, {bad} failed, {counts['skipped']} skipped "
          f"in {time.monotonic() - started:.0f} s ({len(running)} parts at once)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
