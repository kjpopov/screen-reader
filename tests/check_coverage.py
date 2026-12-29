"""Measure application line coverage on this checkout and optionally a PR base."""

import argparse
import os
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

MINIMUM = 80
MAX_DROP = 5


def percentage(report):
    lines = report.read_text(encoding="utf-8").splitlines()
    hit = sum(int(line[3:]) for line in lines if line.startswith("LH:"))
    total = sum(int(line[3:]) for line in lines if line.startswith("LF:"))
    if not 0 <= hit <= total or total == 0:
        raise ValueError(f"Invalid line coverage in {report}")
    return Fraction(100 * hit, total)


def measure(root):
    print(f"Testing {root}", flush=True)
    with TemporaryDirectory() as temp:
        python = Path(temp) / "python.lcov"
        js = Path(temp) / "javascript.lcov"
        env = dict(
            os.environ, PYTHON=sys.executable, COVERAGE_FILE=str(Path(temp) / "data")
        )

        def run(*args):
            subprocess.run(args, cwd=root, env=env, check=True)

        run(sys.executable, "-m", "coverage", "run", "--source=.", "-m", "pytest", "-q")
        run(
            sys.executable,
            "-m",
            "coverage",
            "lcov",
            "--include=screen_reader/*.py,server.py",
            "-o",
            python,
        )
        run(
            "node",
            "--test",
            "--experimental-test-coverage",
            "--test-coverage-include-all",
            "--test-coverage-include=screen_reader/static/**/*js",
            "--test-reporter=spec",
            "--test-reporter-destination=stdout",
            "--test-reporter=lcov",
            f"--test-reporter-destination={js}",
            *sorted(
                Path("tests", test.name) for test in (root / "tests").glob("*.mjs")
            ),
        )
        return {"Python": percentage(python), "JavaScript": percentage(js)}


def check(current, base):
    passed = True
    for language, value in current.items():
        message = f"{language} line coverage: {float(value):.2f}%"
        if base is not None:
            previous = base[language]
            message += f" (base {float(previous):.2f}%, change {float(value - previous):+.2f} pp)"
            if previous - value > MAX_DROP:
                message += f" — drop exceeds {MAX_DROP} percentage points"
                passed = False
        if value < MINIMUM:
            message += f" — below {MINIMUM}%"
            passed = False
        print(message)
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", type=Path, help="PR base checkout")
    args = parser.parse_args()
    candidate = measure(Path.cwd())
    baseline = measure(args.base.resolve(strict=True)) if args.base else None
    sys.exit(0 if check(candidate, baseline) else 1)
